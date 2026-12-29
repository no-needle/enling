# -*- coding: utf-8 -*-
"""抖店接口上架流水线（复刻影刀 module4「抖店接口上架」）。

职责
----
把飞书/影刀 ``当前商品`` + 素材目录编排成：

1. 解析类目 / 运费
2. 传图前核对主图比例：电脑端约 **1:1**、手机端约 **3:4**；不符则写入 ``block`` 中止
3. ``batchupload`` 串行传图，每张处理完成后立即发送下一张。
   - 每张上传后：``getBadWordHint`` 图片检测 + ``submitPredictTask``
   - **首张电脑主图后**：标题敏感词 → AI 推荐类目 ``predictCategoryN``（软）
     → **立刻 ``getSchema``**
4. 按飞书完整路径核对推荐类目，必要时申请切换。用最终表单匹配规格，组件明确允许时按飞书原名新建缺少的规格组。
5. 其余图继续传完 → 填属性 / 拼 model → ``addWithSchema``

签名策略
--------
- **传图**：可用影刀注入的 ``msToken`` / ``a_bogus``（``client.set_risk_params``）
- **getSchema / addWithSchema**：a_bogus 绑定当次 URL，**不能**复用 check_version
  的签。传入 ``execute_js`` 时走 ``browser_sign``（页内同步 XHR 现签）；
  未传则走 ``ProductPublisher`` 直连（需调用方在步骤前刷新签）。

知识点
------
- 规格图写入 ``spec_values.img_url``（对齐影刀成功包）；若仍返回
  ``10013 不支持设置SKU图``，去掉 ``sku_pic`` 后重试一次
- 面料等成分映射走 ``measure_info``（占比与 value_name 同串，对齐影刀），禁止整段 JSON DIY
- ``previewDetail`` 易 ``10001010A`` → 运费优先显式 ID / 名称映射
"""

from __future__ import annotations

# json：报告 / model 落盘。
import json

# re.search 从规格名中识别包装数量，保留原文用于匹配规格图和库存行。
import re

# dataclass 将预检确定的规格类型和各值的提交字段一起交给组包阶段，避免传图后再猜一次。
from dataclasses import dataclass, replace  # replace 为不可变规格方案附加共用尺码。

# unquote：影刀 URL 里 a_bogus 常被百分号编码。
from urllib.parse import unquote

# Path：素材与报告路径。
from pathlib import Path

# typing：商品 / 回调。
from typing import Any, Callable

from doudian.client import DEFAULT_SESSION_PATH, DoudianClient
from doudian.session.import_cookies import import_cookies_any
from doudian.publish.category import _is_usable, list_category_children, resolve_category_by_names
from domains.product.assets import AssetError, asset_name_hints, find_asset_root
from doudian.publish.sign import (
    ExecuteJs,
    add_with_schema_via_browser,
    analyze_size_info_from_image_via_browser,
    get_freight_template_list_via_browser,
    get_schema_via_browser,
    query_params_without_sign,
    refetch_schema_via_browser,
    signed_json_post,
)
from doudian.publish.anti_risk import (
    AntiRiskConfig,
    apply_risk_flags,
    load_anti_risk_config,
    simulate_manual_prefetch,
)
from doudian.publish.measure_attr import (
    build_measure_property_values,
    parse_composition_map,
)
from .feishu_product import (
    DEFAULT_FOLDERS,
    FREIGHT_TEMPLATE_OPTIONS_ACTION,
    build_freight_options_model,
    build_skus_from_product,
    category_names_from_product,
    ensure_first,
    list_images,
    list_unsupported_images,
    match_freight_id_from_options,
    normalize_attr_value,
    parse_freight_template_list,
    parse_freight_template_options,
    read_image_size,
    resolve_asset_dir,
    resolve_freight_id_safe,
    validate_main_image_aspects,
)
from doudian.publish.product import (
    TOP_LEVEL_CONTEXT_KEYS,
    ProductApiError,
    ProductPublisher,
    build_pic_value,
    build_publish_model,
    build_sku_detail,
    build_spec_detail,
    extract_schema_context,
    goods_category_from_resolve,
    list_category_property_defs,
    schema_default_values,
    schema_prefilled_properties,
    wrap_schema_field,
)
from .size_images import (
    needs_size_info_ai, resolve_size_image_paths, resolve_size_image_url, size_info_already_filled,
)
from doudian.publish.size_ai import (
    analyze_size_info_from_image,
    ensure_size_fields_or_raise,
    extract_size_fields_from_refetch,
    merge_size_fields_into_model,
)

# 可选：提交前刷新签名的回调 ``() -> {"msToken","a_bogus"}``
RefreshSign = Callable[[], dict[str, str]]

from domains.doudian_publishing.identity import attach_product_identity, build_product_link


def dump_report(
    report: dict[str, Any],
    report_dir: str | Path | None = None,
    *,
    filename: str = "yingdao_publish_report.json",
) -> Path:
    """把报告写到素材旁（或 cwd）。"""
    base = Path(report_dir) if report_dir else Path(".")
    base.mkdir(parents=True, exist_ok=True)
    path = base / filename
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report["report_path"] = str(path)
    return path


def inject_risk(
    client: DoudianClient,
    *,
    ms_token: str | None = None,
    a_bogus: str | None = None,
    csrf_token: str | None = None,
    fx_token: str | None = None,
) -> None:
    """写入/刷新风控参数（会 unquote）。"""
    kwargs: dict[str, Any] = {}
    if ms_token:
        kwargs["ms_token"] = unquote(str(ms_token).strip())
    if a_bogus:
        kwargs["a_bogus"] = unquote(str(a_bogus).strip())
    if csrf_token:
        kwargs["csrf_token"] = str(csrf_token).strip()
    if fx_token:
        kwargs["fx_token"] = str(fx_token).strip()
    if kwargs:
        client.set_risk_params(**kwargs)


def ensure_session_from_cookie(
    cookie: Any,
    *,
    session_path: str | Path | None = None,
) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
    """Cookie 头 / JSON / 列表 → Session 文件。

    返回 ``(path, payload, cookie_list)``。缺 ``sessionid`` 时抛 ``ValueError``。
    """
    try:
        path, payload = import_cookies_any(cookie, session_path=session_path)
    except Exception as exc:  # noqa: BLE001 — SessionImportError 等
        raise ValueError(str(exc)) from exc
    return path, payload, list(payload.get("cookies") or [])


def _url_values(urls: list[str]) -> list[dict[str, str]]:
    """飞书/schema 图字段 values：``[{"url": "..."}, ...]``。"""
    return [{"url": u} for u in urls if u]


def _guess_image_type(url: str) -> str:
    low = str(url or "").lower()
    for ext in ("png", "webp", "gif", "jpeg", "jpg"):
        if f".{ext}" in low:
            return "jpg" if ext == "jpeg" else ext
    return "jpg"


def _soft_image_checks(
    pub: ProductPublisher,
    *,
    field: str,
    urls_so_far: list[str],
    latest_url: str,
    category_leaf_id: Any,
    report: dict[str, Any],
) -> None:
    """每张上传后：getBadWordHint 图片敏感词 + submitPredictTask 素材预测。

    失败只记 warn，不阻断后续传图（对齐人手检测失败仍可继续填表）。
    """
    label = field or "pic"
    try:
        pub.get_bad_word_hint(
            label,
            category_leaf_id=category_leaf_id,
            values=_url_values(urls_so_far),
            value="",
        )
        report.setdefault("ok", []).append(f"图片检测 getBadWordHint({label})")
    except Exception as exc:  # noqa: BLE001
        report.setdefault("warn", []).append(
            f"图片检测 getBadWordHint({label}) 失败: {exc}"
        )
    try:
        pub.submit_predict_task(
            files=[
                {
                    "type": _guess_image_type(latest_url),
                    "url": latest_url,
                }
            ]
        )
        report.setdefault("ok", []).append("图片检测 submitPredictTask")
    except Exception as exc:  # noqa: BLE001
        report.setdefault("warn", []).append(
            f"图片检测 submitPredictTask 失败: {exc}"
        )


def _soft_title_badword(
    pub: ProductPublisher,
    *,
    title: str,
    category_leaf_id: Any,
    report: dict[str, Any],
) -> None:
    """首张主图上传后：标题敏感词检测（``_field=title`` / ``key=name``）。"""
    text = str(title or "").strip()
    if not text:
        report.setdefault("warn", []).append("跳过标题敏感词：标题为空")
        return
    try:
        pub.get_bad_word_hint(
            "title",
            category_leaf_id=category_leaf_id,
            title=text,
            value=text,
        )
        report.setdefault("ok", []).append("标题敏感词 getBadWordHint(title)")
    except Exception as exc:  # noqa: BLE001
        report.setdefault("warn", []).append(f"标题敏感词检测失败: {exc}")


def _soft_recommend_title(
    pub: ProductPublisher,
    image_url: str,
    execute_js: ExecuteJs | None,
    report: dict[str, Any],
) -> None:
    """首张电脑主图上传后请求标题建议，保留飞书定稿，类目仍由独立流程处理。"""
    path = "/product/tproduct/getRecommendTitle"
    if not image_url.strip():
        report.setdefault("warn", []).append("跳过标题推荐：首图 URL 为空")
        return
    try:
        # 抓包中请求体和查询串各有自己的 _lid，分别由当前会话生成。
        payload = {"img_url": image_url.strip(), "action_type": "manual", **pub._common_body_fields()}
        if execute_js is not None:
            body = signed_json_post(execute_js, path, payload, query_params_without_sign(pub.client))
        else:
            body = pub._ensure_ok(pub.client.post(path, json=payload), path=path)
        # 未确认响应中标题的具体结构，只记录是否返回数据，不将建议当成类目。
        report["ai_title_recommend"] = {
            "code": body.get("code", body.get("st")), "has_data": bool(body.get("data")),
        }
        if not body.get("data"):
            report.setdefault("warn", []).append("getRecommendTitle 未返回标题建议")
    except Exception as exc:
        # 浏览器异常可能包含带会话参数的完整 URL，避免写入任务报告。
        report.setdefault("warn", []).append(f"getRecommendTitle 请求失败（{type(exc).__name__}），保留原标题")


def _soft_ai_recommend_category(
    pub: ProductPublisher,
    *,
    title: str,
    pic_urls: list[str],
    report: dict[str, Any],
    execute_js: ExecuteJs | None = None,
) -> dict[str, Any]:
    """用当前发布页预测类目，保留完整候选集供飞书类目核对。"""
    text = str(title or "").strip()
    if not text or not pic_urls:
        raise ValueError("类目预测缺少标题或首图")
    post_json = None
    if execute_js is not None:
        # 每次轮询重新获取公共参数，避免复用前一次请求的会话字段。
        def post_json(path, payload):
            return signed_json_post(execute_js, path, payload, query_params_without_sign(pub.client))

    try:
        body = pub.predict_category_n_until_done(
            title=text,
            pic_urls=list(pic_urls),
            poll=True,
            post_json=post_json,
        )
        data = body.get("data") if isinstance(body, dict) else None
        data = data if isinstance(data, dict) else {}
        cands = data.get("candidate_category_details") or []
        if not isinstance(cands, list):
            cands = []
        leaf = ""
        full_name = ""
        if cands and isinstance(cands[0], dict):
            schema_v = cands[0].get("schema_value") or {}
            if isinstance(schema_v, dict):
                leaf = str(schema_v.get("category_leaf_id") or "")
            full_name = str(cands[0].get("category_full_name") or "")
            if not leaf:
                # 四级类目存在时三级只是父节点，字符串 "0" 表示没有四级。
                fourth = str(cands[0].get("fourth_cid") or "").strip()
                leaf = fourth if fourth.isdigit() and int(fourth) > 0 else str(cands[0].get("third_cid") or "")
        async_id = str(data.get("async_task_id") or "")
        status = str(data.get("async_task_status") or "")
        report.setdefault("ok", []).append(
            f"AI推荐类目 predictCategoryN status={status or '-'} "
            f"n={len(cands)} leaf={leaf or '-'} {full_name or ''}".strip()
        )
        report["ai_category_predict"] = {
            "code": body.get("code") if isinstance(body, dict) else None,
            "async_task_status": status or None,
            "async_task_id": async_id or None,
            "detail_n": len(cands),
            "category_leaf_id": leaf or None,
            "category_full_name": full_name or None,
            "select_category_limit": data.get("select_category_limit"),
        }
        if status.lower() not in {"", "success", "succeeded", "done"} or not data:
            raise ValueError("预测结果未就绪")
        return data
    except Exception as exc:
        # 请求异常可能含完整 URL，只保留业务错误码，避免凭据进入飞书。
        code = getattr(exc, "code", None)
        raise ValueError(f"类目预测未完成，请检查发布页后重试（{code or type(exc).__name__}）") from None


def _category_leaf(row: dict[str, Any]) -> str:
    """兼容推荐详情的 schema_value 和强制列表里的多级编号。"""
    schema = row.get("schema_value") or {}
    for source in (schema, row):
        for key in ("category_leaf_id", "leaf_cid", "fourth_cid", "third_cid", "second_cid", "first_cid"):
            value = str(source.get(key) or "").strip()
            if value.isdecimal() and int(value) > 0:
                return value
    return ""


class _NoAvailableRecommendation(ValueError):
    """推荐列表已返回但无可用项，区别于网络错误或预测尚未完成。"""


def _category_disabled(row):
    """推荐和申诉共用禁用条件，商品类型 0 表示普通商品。"""
    types = row.get("support_product_types") or []
    return bool(
        row.get("deleted") or row.get("disable_desc")
        or str(row.get("status", 0)) != "0" or str(row.get("forbidden_status", 0)) != "0"
        or (types and "0" not in {str(item) for item in types})
    )


def _usable_recommendations(data):
    """普通选类与申请前的起始表单必须遵守相同的经营资质、禁用项和强制列表。"""
    candidates = data.get("candidate_category_details") or []
    required = data.get("must_use_all_category") or []
    restricted = data.get("select_category_limit") == "not_support_manual_select"
    allowed = {_category_leaf(row) for row in required} if restricted and required else None
    rows = candidates or required
    if not rows:
        raise ValueError("平台未返回推荐类目，请核对商品标题和首图")
    # 同一类目可能同时出现在两张列表中，任一明确禁用信号都不能忽略。
    blocked = {_category_leaf(row) for row in [*candidates, *required] if _category_disabled(row)}
    return [row for row in rows if (leaf := _category_leaf(row)) and leaf not in blocked
            and (allowed is None or leaf in allowed)]


def _choose_category(client, data: dict[str, Any], original: dict[str, Any]) -> dict[str, Any]:
    """找到可用的推荐表单。与飞书目标不同的表单只用于发起切换。"""
    rows = _usable_recommendations(data)
    target = str(original.get("category_leaf_id") or "")
    cache = {}
    # 稳定排序只把飞书命中项提前，其余仍遵循平台给出的推荐次序。
    for row in sorted(rows, key=lambda item: _category_leaf(item) != target):
        leaf = _category_leaf(row)
        if leaf == target:
            return original
        # 按编号逐级精确核对，避免同名类目或搜索回退导致跨行业误选。
        fields = {**row, **(row.get("schema_value") or {})}
        parent = 0
        path = []
        for level, key in enumerate(("first_cid", "second_cid", "third_cid", "fourth_cid"), 1):
            cid = str(fields.get(key) or "0")
            if not cid.isdecimal() or int(cid) == 0:
                break
            if parent not in cache:
                cache[parent] = list_category_children(client, parent)
            node = next((n for n in cache[parent] if str(n.get("id")) == cid and _is_usable(n)), None)
            if not node:
                break
            path.append({**node, "level": level})
            parent = int(cid)
            if node.get("is_leaf") in (True, 1, "1"):
                if cid == leaf and level >= 3:
                    return goods_category_from_resolve({"path": path, "category_id": parent})
                break
    candidates = data.get("candidate_category_details") or data.get("must_use_all_category") or []
    names = "、".join(str(r.get("category_full_name") or _category_leaf(r)) for r in candidates[:5])
    raise _NoAvailableRecommendation(f"没有可用的推荐类目（{names}），请核对店铺类目资质及开通状态")


def _select_publish_category(client, data, original, *, product=None):
    """常规商品按飞书选类。计量型卫生巾仅在平台推荐且店铺已开通时采用成功包的类目。"""
    # 影刀成功包的四个包装属于颜色分类，安睡裤的套餐类型要求结构化计量值。
    # 必须先选对类目再取整张表单，不能把另一类目的 cp_id 塞进安睡裤表单。
    if (product and product.get("销售产品") == "计量型卫生巾"
            and product.get("规格模版名称") == "计量型卫生巾_抖音_规格_20261012021"
            and original.get("third_cname") == "安睡裤/安心裤"):
        candidates = [row for row in _usable_recommendations(data) if _category_leaf(row) == "1000005950"]
        if not candidates:
            raise ValueError("计量型卫生巾的推荐列表中没有可用的「其他孕产用品」，请核对类目和店铺资质")
        selected = _choose_category(client, {**data, "candidate_category_details": candidates}, {})
        return selected, False
    target = _category_leaf(original)
    if not target:
        # 兼容未提供类目路径的精简商品。传了完整路径却解析失败时由入口提前阻断。
        return _choose_category(client, data, original), False
    if any(_category_leaf(row) == target for row in _usable_recommendations(data)):
        return original, False
    for key in ("candidate_category_details", "must_use_all_category"):
        for row in data.get(key) or []:
            if _category_leaf(row) == target and _category_disabled(row):
                raise ValueError("飞书目标类目不可用，请核对经营资质")
    if data.get("support_category_appeal") is not True:
        raise ValueError("推荐中没有可选的飞书目标类目，平台未开放类目申诉")
    if data.get("is_hit_category_appeal_num_limit") is not False:
        raise ValueError("类目申诉次数已达上限或额度未确认")
    return original, True


def _switch_category_schema(pub, execute_js, source, target_id, title, pic_urls):
    """复用首张表单的发布会话，在同一发布流程内向平台申请切换类目。"""
    # 影刀 getSchema 抓包中 context 指向新类目，model.goods_category 仍是旧类目。
    # 保留空数组和 false 等真实表单值，只去掉展示规则，防止把旧规则当新类目的输入。
    model = {
        key: {"value": field["value"]}
        for key, field in source["data"]["model"].items()
        if isinstance(field, dict) and "value" in field
    }
    if not _category_leaf(model.get("goods_category", {}).get("value") or {}):
        raise ValueError("推荐表单缺少原类目，无法发起类目切换")
    model.update(
        title=wrap_schema_field(title),
        pic=wrap_schema_field(build_pic_value(pic_urls)),
        goods_category_appeal=wrap_schema_field(True),
    )
    context = extract_schema_context(source)
    feature = dict(context.get("feature") or {})
    if not feature.get("session_publish_id"):
        feature["session_publish_id"] = pub.ensure_publish_id()
    feature.update(
        is_publish_by_pic="true", publish_by_pic="true", is_in_category_page="true",
        pub_by_pic_entry_scene="2", image_smart_publish_info=json.dumps(pic_urls, ensure_ascii=False),
    )
    context.update(category_id=str(target_id), operation_type="select_normal,category_switch", feature=feature)
    if execute_js is not None:
        return signed_json_post(
            execute_js, "/product/tproduct/getSchema",
            {"context": context, "model": model, **pub._common_body_fields()},
            query_params_without_sign(pub.client),
        )
    return pub.get_schema(category_leaf_id=target_id, context=context, model=model,
                          operation_type=context["operation_type"], category_appeal=True)


def _appeal_properties(pub, execute_js, schema, product, leaf_id):
    """按申请表单解析品牌和产品名称，校验与最终提交共用同一份属性。"""
    attrs = dict(product.get("上架属性") or {})
    fields = {item["label"]: item["id"] for item in list_category_property_defs(schema)}
    # 仅补表单实际要求的字段，其他品类可能没有产品名称输入框。
    for label, sources in (("品牌", ("品牌",)), ("产品名称", ("产品名称", "产品简称", "产品简称__", "销售产品"))):
        if label in fields and not attrs.get(label):
            value = _attr_text(product, *sources)
            if value:
                attrs[label] = value
    props, errors = _resolve_publish_properties(schema, {**product, "上架属性": attrs})
    if errors:
        raise ValueError("；".join(errors))
    name_id = fields.get("产品名称")
    if not name_id:
        return props
    # 抓包中失焦校验仅携带两项的编号和文字，不附带最终提交所需的 diy_type。
    selected = {}
    for label in ("产品名称", "品牌"):
        pid = fields.get(label)
        if not pid:
            continue
        values = props.get(pid) or []
        if len(values) != 1 or not values[0].get("value_name"):
            raise ValueError(f"类目申请缺少唯一的{label}")
        if label == "品牌" and str(values[0].get("value_id") or "0") == "0":
            raise ValueError("飞书品牌未匹配到当前类目的授权品牌")
        selected[pid] = [{key: values[0][key] for key in ("value_id", "value_name")}]
    path = "/product/tproduct/getBadWordHint"
    params = {"_field": f"category_properties.{name_id}"}
    payload = {
        "category_leaf_id": int(leaf_id), "category_properties": selected,
        "context_str": ProductPublisher._BADWORD_CONTEXT_STR,
        "key": "category_property_value_validation_blur",
        "product_type": "0", "property_id": int(name_id), **pub._common_body_fields(),
    }
    try:
        if execute_js is not None:
            params.update(query_params_without_sign(pub.client))
            body = signed_json_post(execute_js, path, payload, params)
        else:
            body = pub._ensure_ok(pub.client.post(path, params=params, json=payload), path=path)
    except Exception as exc:
        raise ValueError(f"类目申请属性校验请求失败（{type(exc).__name__}）") from None
    result = body.get("data") or {}
    if result.get("should_reject") is not False:
        raise ValueError("类目申请属性未通过：" + str(result.get("reject_reason") or "未返回明确校验结果"))
    return props


_COLOR_LABELS = {"颜色", "颜色分类"}
# 飞书旧模板把包装数量也放在“颜色分类”下。允许“计量型2包+产褥垫”和“3盒【推荐】”
# 这类后缀，但不把重量、容量或仅有一个数字的色号当作套餐。
_PACKAGE_COUNT = re.compile(
    r"(?:\d+|[一二三四五六七八九十百两]+)\s*(?:包|盒|袋|箱|卷|件|条|片|个|套)装?(?=$|[\s+＋×*【（(])"
)
_COSMETIC_LABELS = ("是否为化妆品", "是否为特殊用途化妆品")


def _affirmed_cosmetics(product: dict[str, Any]) -> set[str]:
    """只认飞书明确且无冲突的“是”。两个属性独立取值，上架属性优先于商品顶层同名字段。"""
    attrs = product.get("上架属性") or {}
    affirmed = set()
    for label in _COSMETIC_LABELS:
        # 兼容单选、富文本和关联记录。汇总同名字段，避免“是、否”混填时取到最后一项。
        sources = [value for key, value in attrs.items() if str(key).strip() == label]
        answers = set()
        for raw in sources or [product.get(label)]:
            choices = normalize_attr_value([raw] if isinstance(raw, dict) else raw)
            answers.update(text.strip() for text in choices if text.strip())
        if answers == {"是"}:
            affirmed.add(label)
    return affirmed


def _omitted_property_ids(schema_body: dict[str, Any], affirmed: set[str]) -> set[str]:
    """按最终类目决定哪些属性必须留空，飞书映射和平台预填共用这一判断。"""
    data = schema_body.get("data") or schema_body
    props = (data.get("model") or {}).get("category_properties") or {}
    omitted = set()
    for item in props.get("items") or []:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        label = str(item.get("label") or "").strip()
        required = item.get("required")
        # 颜色沿用原规则。化妆品选填项只有飞书明确填“是”才保留，必填项留给后续匹配“是/否”。
        # 直接读原始标记，避免将非空字符串 "false" 或 "0" 转为布尔真。
        if label in _COLOR_LABELS and required is False:
            omitted.add(str(item["id"]))
        elif (label in _COSMETIC_LABELS and label not in affirmed
              and str(required).strip().lower() not in {"true", "1"}):
            omitted.add(str(item["id"]))
    return omitted


@dataclass(frozen=True)
class _SpecPlan:
    """规格值顺序与输入 SKU 一致。平台允许新建的组和旧版自由规格都没有 cp_id。"""

    name: str
    cp_id: int | None = None
    values: tuple[dict[str, Any], ...] = ()
    measure_group_id: str | None = None
    custom_group: bool = False
    include_default: bool = True
    shared_size: "_SpecPlan | None" = None
    shared_pack: dict[str, Any] | None = None


def _standard_spec_options(nodes, cp_id, parent=""):
    """逐层遍历联动下拉列表。色系只作分组，只有对应销售属性的叶选项能用作 SKU。"""
    for node in nodes or []:
        if not isinstance(node, dict) or node.get("disabled") or node.get("available") is False:
            continue
        name = str(node.get("value") or "").strip()
        if node.get("children"):
            yield from _standard_spec_options(node["children"], cp_id, name)
            continue
        if node.get("is_leaf") is False or str(node.get("cp_id", cp_id)) != str(cp_id):
            continue
        value_id = str(node.get("cpv_id") or "")
        if name and value_id.isdecimal() and int(value_id) > 0:
            yield name, int(value_id), parent


# 飞书用下划线分隔品名、单件数量和包装数量。这里只识别结构，单位是否合法由
# 单品模板各自的 unit_options 决定，避免把“20张_1盒”等未授权单位当成普通自定义值。
_PACKAGE_PARTS = re.compile(r"([^_]+)_([0-9]+)([^\d_\s]+)_([0-9]+)([^\d_\s]+)")


def _measured_package_values(rule, values):
    """按抖店单品模板构造计量值，展示名和提交的单位、连接符来自同一组模块。"""
    templates = [t for t in rule.get("measure_templates") or []
                 if t.get("display_name") == "单品" and not t.get("disabled") and t.get("available") is not False]
    if len(templates) != 1 or not templates[0].get("template_id"):
        raise ValueError("套餐类型缺少唯一可用的单品计量模板，请核对当前类目")
    template = templates[0]
    modules = template.get("value_modules") or []
    if len(modules) != 3 or modules[0].get("unit_options") or any(not m.get("module_id") for m in modules):
        raise ValueError("套餐类型单品模板与品名、单件数量、包装数量不匹配")
    fields = []
    for raw in values:
        match = _PACKAGE_PARTS.fullmatch(raw)
        if not match:
            raise ValueError(f"套餐类型「{raw}」格式不一致，请按品名_20片_1盒填写")
        label, count, unit, packs, package = match.groups()
        parts = []
        for module, text, suffix_unit in zip(modules, (label, count, packs), (None, unit, package), strict=True):
            part = {"module_id": module["module_id"], "prefix": module.get("prefix") or "",
                    "suffix": module.get("suffix") or "", "value": text}
            if suffix_unit:
                # 片数与盒数各有独立的单位列表，不能把其它类目的单位编号直接带进来。
                ids = {o.get("value") for o in module.get("unit_options") or []
                       if o.get("label") == suffix_unit and o.get("value")
                       and not o.get("disabled") and o.get("available") is not False}
                if len(ids) != 1:
                    raise ValueError(f"套餐类型「{raw}」无法匹配单品模板单位「{suffix_unit}」")
                limits = module.get("validate_rule") or {}
                amount = int(text)
                if (amount < 1 or (limits.get("min") is not None and amount < float(limits["min"]))
                        or (limits.get("max") is not None and amount > float(limits["max"]))):
                    raise ValueError(f"套餐类型「{raw}」数量超出单品模板范围")
                part.update(unit_id=ids.pop(), unit_name=suffix_unit)
            parts.append(part)
        display = "".join(p["prefix"] + p["value"] + p.get("unit_name", "") + p["suffix"] for p in parts)
        fields.append({"name": display, "invalid": False,
                       "measure_info": {"template_id": template["template_id"], "values": parts}})
    return tuple(fields)


def _resolve_spec_values(group, values):
    """按名称精确匹配标准值，只有该规格本身允许自定义时才创建新值。"""
    rule = group["additions"]
    name = rule["name"].strip()
    if group.get("available") is False or group.get("disabled") or group.get("hidden"):
        raise ValueError(f"当前类目销售规格「{name}」不可用，请核对规格模板")
    raw_id = str(rule.get("cp_id") or "")
    if not raw_id.isdecimal() or int(raw_id) <= 0:
        raise ValueError(f"当前类目销售规格「{name}」缺少有效的 cp_id")
    cp_id = int(raw_id)
    if (name == "套餐类型" and rule.get("ui_type") == "measure" and rule.get("support_diy") is not False
            and any(_PACKAGE_PARTS.fullmatch(v) for v in values)):
        fields = _measured_package_values(rule, values)
        return _SpecPlan(name, cp_id, fields, str(group.get("id") or ""), include_default=False)
    options = {}
    for label, value_id, parent in _standard_spec_options(rule.get("property_values"), cp_id):
        options.setdefault(label, set()).add((value_id, parent))
    fields = []
    for value in values:
        matches = options.get(value.strip())
        if matches:
            if len(matches) > 1:
                raise ValueError(f"销售规格「{name}」的「{value}」命中重名标准值，请核对抖店选项")
            value_id, parent = next(iter(matches))
            item = {"cpv_id": value_id}
            if parent:
                item["type_name"] = parent
        elif rule.get("support_diy") is True:
            # 影刀在已存在的规格类型下创建选项，cpv_id=0 与标准值的正整数编号不同。
            item = {"cpv_id": 0, "type_name": "自定义"}
        else:
            raise ValueError(f"销售规格「{name}」未匹配标准值「{value}」，且该项未明确允许自定义")
        fields.append(item)
    return _SpecPlan(name, cp_id, tuple(fields))


def _wet_paper_specs(group, values, product):
    """湿厕纸手动包用模板 83。优先使用在线模块及单位，缺少模板时仅复用同类目同属性的抓包结构。"""
    rule = group["additions"]
    if (str(rule.get("cp_id")) != "1870" or group.get("disabled") or group.get("hidden")
            or group.get("available") is False or rule.get("support_diy") is False):
        raise ValueError("当前湿厕纸包装规格不可用，请核对平台计量模板")
    templates = rule.get("measure_templates")
    if templates is None:
        templates = [{"template_id": 83, "value_modules": [
            {"module_id": 212},
            {"module_id": 114, "suffix": "*", "unit_options": [{"label": "抽", "value": 150}]},
            {"module_id": 213, "unit_options": [{"label": "包", "value": 121}]},
        ]}]
    # 计量模板的显示名可能随店铺变化，用编号识别，并复用单品模板的单位和范围校验。
    selected = [dict(t, display_name="单品") for t in templates if str(t.get("template_id")) == "83"]
    draws = _attr_text(product, "抽数")
    rows = product.get("规格模板_list") or {}
    parts = []
    for raw in values:
        match = re.fullmatch(r"([1-9]\d*)片([1-9]\d*)提", raw)
        if not match or draws != match[1] + "抽":
            raise ValueError(f"包装规格「{raw}」与飞书抽数不匹配，请核对每包抽数")
        short = str((rows.get(raw) or {}).get("聚水潭_商品简称") or "")
        packs = re.fullmatch(r"【?[^+＋*×】]+[*×]([1-9]\d*)包】?", short)
        if not packs or packs[1] != match[2]:
            raise ValueError(f"包装规格「{raw}」无法确认包数，请核对聚水潭商品简称")
        parts.append(f"{raw}_{draws}_{packs[1]}包")
    fields = _measured_package_values({"measure_templates": selected}, parts)
    return _SpecPlan("包装规格", 1870, fields, str(group.get("id") or "10000"), include_default=False)


def _toothbrush_pack(group):
    """牙刷手动包的 607 模板表示单板包装，套餐内的支数仍由第一组规格描述。"""
    rule = group["additions"]
    if (str(rule.get("cp_id")) != "5116" or group.get("disabled") or group.get("hidden")
            or group.get("available") is False):
        raise ValueError("牙刷商品规格不可用，请核对当前类目")
    templates = rule.get("measure_templates")
    if templates is not None:
        matches = [t for t in templates if str(t.get("template_id")) == "607"
                   and not t.get("disabled") and t.get("available") is not False]
        if len(matches) != 1:
            raise ValueError("牙刷商品规格缺少可用的 1支*1板 计量模板")
        modules = matches[0].get("value_modules")
        if modules is not None and [str(m.get("module_id")) for m in modules] != ["1314", "1315"]:
            raise ValueError("牙刷商品规格计量模板已变更")
    else:
        modules = None
    parts = []
    for i, (mid, uid, unit, suffix) in enumerate(((1314, 114, "支", "*"), (1315, 220, "板", ""))):
        # 没有下发单位列表时沿用手动包；平台明确限制单位时不绕过限制。
        options = modules[i].get("unit_options") if modules else None
        if options is not None and not any(
            o.get("label") == unit and str(o.get("value")) == str(uid)
            and not o.get("disabled") and o.get("available") is not False for o in options
        ):
            raise ValueError(f"牙刷商品规格计量模板不支持「{unit}」")
        parts.append({"module_id": mid, "unit_id": uid, "unit_name": unit, "value": "1",
                      "prefix": "", "suffix": suffix, "extra": {"unit_rule_type": "不区分单位"}})
    return {"name": "1支*1板", "invalid": False, "cpv_path": [{"cp_id": 5116, "cpv_id": 0}],
            "measure_info": {"template_id": 607, "values": parts}}


def _check_category_specs(body, name, values, images, *, product=None, other_axes=()) -> _SpecPlan:
    """先认最终类目的规格项，再校验整组数量、长度和图片。"""
    field = (body["data"].get("model") or {}).get("spec_detail") or {}
    rules = field.get("additions") or {}
    name = name.strip()
    if field.get("available") is False or field.get("disabled") or field.get("hidden"):
        raise ValueError(f"当前类目商品规格不可编辑，无法填写「{name}」")
    # 切换后临时 id 和顺序都可能改变。items[].additions 记录每一项的权限；
    # value 中空的 spec_values 仅为占位，不能据此判断支持自定义。
    items = [g for g in field.get("items") or [] if isinstance(g, dict)]
    groups = {}
    for item in items:
        label = str((item.get("additions") or {}).get("name") or "").strip()
        if label:
            groups.setdefault(label, []).append(item)
    if name in _COLOR_LABELS and name not in groups:
        # 部分类目把相同销售属性显示为“颜色”，仅在另一名称唯一命中时对齐。
        name = next((label for label in groups if label in _COLOR_LABELS), name)
        # 安睡裤等类目切换后只提供“套餐类型”和“净含量”。整组都是包装规格才改用
        # 套餐，组合装不能按净含量填写。这里只换组名，仍由最终表单校验必填项、
        # 可用性、标准值和自定义权限，避免沿用切换前的编号或改写 SKU 名称。
        if name not in groups and "套餐类型" in groups and values and all(_PACKAGE_COUNT.search(v) for v in values):
            name = "套餐类型"
    # 影刀尺码模板的 selected_size 只有均码。只对同款护脐带的包装组合补第二维，
    # 不把模板编号当销售属性编号，也不把同类目的儿童肚兜或显式尺码改为均码。
    category = (body["data"].get("context") or {}).get("category_id") or _category_leaf(
        ((body["data"].get("model") or {}).get("goods_category") or {}).get("value") or {}
    )
    # 仅处理湿厕纸的必填包装组，保留原始 values 供图片和 SKU 引用校验。
    wet_paper = (str(category) == "1000004735" and product and values
                 and (name in _COLOR_LABELS or name == "包装规格")
                 and any(g.get("required") for g in groups.get("包装规格", []))
                 and any(re.fullmatch(r"\d+片\d+提", v) for v in values))
    if wet_paper:
        name = "包装规格"
    shared_pack = None
    packs = groups.get("商品规格", [])
    if (str(category) == "1000003604" and name != "商品规格" and len(packs) == 1
            and packs[0].get("required")):
        shared_pack = _toothbrush_pack(packs[0])
    shared_size = None
    if (str(category) == "1000009587" and name in _COLOR_LABELS and values
            and all(re.fullmatch(r"纱布护脐带1盒(?:\+(?:防水贴|碘伏棉签)[1-9]\d*盒)*", v) for v in values)
            and len(groups.get("尺码大小", [])) == 1 and groups["尺码大小"][0].get("required")):
        shared_size = _resolve_spec_values(groups["尺码大小"][0], ["均码"])
    for group in [field, *items, *(field.get("value") or [])]:
        if not isinstance(group, dict) or not group.get("required"):
            continue
        label = str((group.get("additions") or {}).get("name") or group.get("label") or group.get("name") or "").strip()
        # 多维表单逐轴校验，另一轴的必填性由它自己的标准值解析负责。
        if label in other_axes:
            continue
        if label in _COLOR_LABELS and (label != name or label not in groups):
            raise ValueError(f"当前类目必填销售规格「{label}」，请在抖店选择标准颜色值")
        if shared_pack and label == "商品规格":
            continue
        if shared_size and label == shared_size.name:
            continue
        if group is not field and label and label != name:
            raise ValueError(f"当前类目必填销售规格「{label}」，请核对飞书规格模板")
    if name in groups:
        if len(groups[name]) != 1:
            raise ValueError(f"当前类目销售规格「{name}」重名，无法唯一匹配")
        plan = (_wet_paper_specs(groups[name][0], values, product) if wet_paper
                else _resolve_spec_values(groups[name][0], values))
    elif groups or (not items and not field.get("value") and rules.get("support_diy") is True
                    and "support_default" in rules):
        # 电动修甲刀没有预定义组，但明确下发自由组和默认占位权限。复用自建组路径，
        # 保留飞书组名，图片只写在规格值上。缺少这些权限的旧表单继续使用下方兼容逻辑。
        # 披肩表单只推荐「尺码」，组件级 support_diy 允许另建「颜色分类」。
        # 子项的同名开关只允许添加该项的值，不能据此新建组或跳过已有组的标准值检查。
        # 手动包允许牙刷创建“规格”组。只有权限缺省时参考抓包，显式禁止时仍拦截。
        allow_pack = shared_pack and name == "规格" and "support_diy" not in rules
        if not name or rules.get("disable_add") is True or (rules.get("support_diy") is not True and not allow_pack):
            raise ValueError(f"当前类目没有销售规格「{name}」，可选规格：{'、'.join(groups)}")
        plan = _SpecPlan(name, custom_group=True, include_default=rules.get("support_default") is True)
    else:
        # 老表单无分组定义，只有组件明确允许 DIY 时才能把可选颜色改为自由规格。
        if name in _COLOR_LABELS and rules.get("support_diy") is not True:
            raise ValueError(f"当前类目未明确允许用自定义规格替代「{name}」，请核对抖店标准规格")
        if rules.get("support_diy") is False:
            raise ValueError("当前类目不支持现有自定义规格，请调整规格模板")
        plan = _SpecPlan("规格" if name in _COLOR_LABELS else name)
    display_names = [v["name"] for v in plan.values] if plan.measure_group_id is not None else values
    for key, size, label in (
        ("spec_single_limit", len(values), "规格数量"),
        ("spec_value_limit", len(values), "规格值数量"),
        ("spec_item_len_limit", len(plan.name), "规格名称长度"),
        ("spec_value_len_limit", max(map(len, display_names), default=0), "规格值长度"),
    ):
        limit = int(rules.get(key) or 0)
        if 0 < limit < size:
            raise ValueError(f"{label}超出当前类目上限 {limit}")
    if rules.get("all_spec_pic_required") is True:
        missing = [value for value in values if value not in images]
        if missing:
            raise ValueError("当前类目要求补齐规格图：" + "、".join(missing))
    return replace(plan, shared_size=shared_size, shared_pack=shared_pack)


def _check_category_schema(body: dict[str, Any], leaf_id: Any, appeal: bool) -> None:
    """getSchema 成功只代表取到表单，仍需确认实际选中类目与申诉开关。"""
    data = body.get("data") or {}
    model = data.get("model") or {}
    field = model.get("goods_category_appeal") or {}
    category = model.get("goods_category") or {}
    context_id = (data.get("context") or {}).get("category_id")
    model_id = _category_leaf(category.get("value") or {})
    if any(str(cid) != str(leaf_id) for cid in (context_id, model_id) if cid):
        raise ValueError("平台返回类目与任务目标不一致")
    if appeal and (not (context_id or model_id) or field.get("value") is not True
                   or field.get("disabled") or field.get("available") is False):
        raise ValueError("平台未确认目标类目申诉，请在抖店核对类目及资质")
    if not appeal and field.get("value") is True:
        raise ValueError("平台要求额外类目申诉，请核对类目")
    check = (category.get("additions") or {}).get("category_prefill_check") or {}
    if str(check.get("block_type", 0)) != "0":
        raise ValueError("平台类目预检查拦截，请核对类目及资质")


def _attr_text(product: dict[str, Any], *keys: str) -> str:
    """从商品顶层或「上架属性」取第一个非空文本。"""
    attrs = product.get("上架属性")
    attrs = attrs if isinstance(attrs, dict) else {}
    for key in keys:
        raw = product.get(key)
        if raw in (None, "", [], {}):
            raw = attrs.get(key)
        values = [
            value.strip()
            for value in normalize_attr_value(raw)
            if str(value).strip()
        ]
        if values:
            return values[0]
    return ""


def _has_measure_template(definition):
    """根据目标类目判断度量字段，避免把默认度量模板误当成平台实际下发的要求。"""
    additions = definition.get("additions") or {}
    return definition["ui_type"].lower() == "measure" or any(
        additions.get(key) for key in ("measure_templates", "measureTemplates", "measure_template", "templates", "template_id")
    )


def _property_composition(definition, raw, values):
    """成分表按原始 JSON 校验。格式错误时阻止整段文本作为自定义属性提交。"""
    label = definition["label"].strip()
    text = values[0] if len(values) == 1 else ""
    if text.startswith("{") and (label == "面料材质" or _has_measure_template(definition)):
        try:
            # 先保留键值对，避免 json.loads 默认静默覆盖同名成分，导致占比丢失。
            pairs = json.loads(text, object_pairs_hook=list)
        except json.JSONDecodeError as exc:
            raise ValueError(f"属性「{label}」成分占比格式错误，请在飞书填写标准 JSON，各项之间用英文逗号分隔") from exc
        components = {}
        for name, amount in pairs:
            name = name.strip()
            if not name or name in components:
                raise ValueError(f"属性「{label}」成分占比中有空白或重复的成分名称")
            components[name] = amount
        composition = parse_composition_map(components)
        if not composition or any(not 0 < float(v.rstrip("%")) <= 100 for v in composition.values()):
            raise ValueError(f"属性「{label}」成分占比无效，请填写大于 0 且不超过 100 的数字")
        return composition
    composition = parse_composition_map(raw)
    if composition is None and text:
        return parse_composition_map(text)
    return composition


def _check_material_alias(definition, values, composition):
    """跨类目借用“材质”前，核实目标字段实际接受的格式，禁止猜测成分及占比。"""
    measure = _has_measure_template(definition)
    if measure and not composition:
        raise ValueError("当前类目「面料材质」要求成分占比，请在飞书补充真实占比，不能只填「材质」")
    if composition:
        if not measure:
            raise ValueError("当前类目未声明「面料材质」成分模板，请按抖店选项填写「面料材质」")
        if any(not 0 < float(pct.strip().rstrip("%")) <= 100 for pct in composition.values()):
            raise ValueError("「面料材质」成分占比无效，请核对飞书材质数据")
        return
    # 直接同名属性沿用原有的影刀新建策略。借用另一个字段时，只有目标类目
    # 明确允许自定义或能匹配到标准选项，才能把飞书值交给后面的统一组包逻辑。
    if definition.get("diy_type") in (None, "", 0, "0", False):
        allowed = {option["value_name"].strip() for option in definition["options"]}
        unknown = [value for value in values if value not in allowed]
        if unknown:
            raise ValueError(f"飞书「材质」的值「{'、'.join(unknown)}」未匹配「面料材质」的标准选项，请核对后填写")


def _resolve_publish_properties(schema_body, product, *, asset_dir=None):
    """按当前类目校验属性标签和枚举，拒绝过期 ID、模糊命中及冲突预填。

    按最终表单区分普通文本、标准选项和手填下拉值。文本框可能带没有编号的建议词。
    飞书键在本类目 schema 中不存在时（如披肩无「产品名称」，但表里有
    「产品简称__」）跳过，不阻断；简称另写入 ``short_product_name``。
    ``asset_dir`` 保留给调用方，当前不参与改写飞书材质。
    """
    attrs = product.get("上架属性")
    explicit = product.get("category_properties")
    if attrs is not None and not isinstance(attrs, dict):
        return {}, ["上架属性必须是字段名和值组成的对象"]
    if explicit is not None and not isinstance(explicit, dict):
        return {}, ["category_properties 必须是属性 ID 和值组成的对象"]

    definitions = list_category_property_defs(schema_body)
    affirmed = _affirmed_cosmetics(product)
    omitted = _omitted_property_ids(schema_body, affirmed)
    # 先过滤要留空的字段，避免飞书名称或旧任务里的属性 ID 将它们带回提交包。
    by_id = {item["id"]: item for item in definitions if item["id"] and item["id"] not in omitted}
    # 飞书模板里「产品简称__」在有「产品名称」的类目里才进 category_properties。
    aliases = {"产品简称": "产品名称", "产品简称__": "产品名称"}
    metadata = {"属性模版名称", "属性模板名称", "渠道类目", "销售渠道", "自动编号"}
    by_label = {}
    for definition in by_id.values():
        by_label.setdefault(definition["label"].strip(), []).append(definition)

    # 只改本次组包副本，移除已解析的原始值，避免旧任务预填或空白键名覆盖本次判断。
    attrs = {key: value for key, value in (attrs or {}).items() if str(key).strip() not in _COSMETIC_LABELS}
    for cosmetic in _COSMETIC_LABELS:
        if cosmetic not in by_label:
            continue
        if len(by_label[cosmetic]) != 1:
            return {}, [f"属性「{cosmetic}」无法唯一匹配当前类目字段"]
        definition = by_label[cosmetic][0]
        explicit = {key: value for key, value in (explicit or {}).items() if str(key) != definition["id"]}
        # 没有肯定回答的选填项已被排除，只有必填项会走“否”。
        choice = "是" if cosmetic in affirmed else "否"
        if not any(opt["value_name"].strip() == choice for opt in definition["options"]):
            return {}, [f"当前类目「{cosmetic}」没有标准选项「{choice}」，请核对抖店表单"]
        attrs[cosmetic] = choice

    result = {}
    errors = []
    _ = asset_dir

    def resolve_values(definition, values):
        label = definition["label"]
        options = definition.get("options") or []
        diy = definition.get("diy_type")
        plain_text = definition["ui_type"] == "text" and diy in (0, "0")
        dropdown = definition["ui_type"] in {"select", "multi_select"}
        if plain_text:
            # 护垫两份 getSchema 中，产品名称有时只返回“卫生护垫”这个建议词，
            # 有时没有 options。没有编号的建议不能用来校验选项 ID，也不限制飞书输入。
            options = [o for o in options if o["value_id"] not in ("", "0", "None")]
        resolved = []
        for name, supplied_id in values:
            matches = {
                option["value_id"]
                for option in options
                if option["value_name"].strip() == name
            }
            if not name or len(matches) > 1:
                errors.append(f"属性「{label}」的值为空或存在重名选项")
                continue
            if matches:
                option_id = matches.pop()
                if not option_id or (
                    supplied_id not in (None, "", "0") and supplied_id != option_id
                ):
                    errors.append(
                        f"属性「{label}」的选项 ID 与名称「{name}」不一致"
                    )
                    continue
                resolved.append({"value_id": option_id, "value_name": name})
                # 护垫和披肩成功包里，可手填的下拉框选中标准值时仍标为 0。
                # 产地也保留完整的选项结构，具体编号始终用本次表单匹配。
                if (dropdown and (str(diy) == "1" or label == "产地")
                        and option_id.isdecimal() and int(option_id) > 0):
                    resolved[-1].update(diy_type=0, measure_info=None, tags=None)
                elif diy not in (None, "", 0, "0", False):
                    resolved[-1]["diy_type"] = diy
                continue
            # 先拦截旧任务的过期编号，避免把已失效的标准值悄悄改成手填值。
            if supplied_id not in (None, "", "0"):
                errors.append(
                    f"属性「{label}」的值「{name}」不在当前类目允许选项中"
                    f"（且预填 value_id={supplied_id} 无效）"
                )
                continue
            if plain_text:
                # 影刀直接录入产品名称、生产企业名称和规格时只提交编号 0 与正文。
                resolved.append({"value_id": "0", "value_name": name})
            elif dropdown and str(diy) == "1" and not definition["required"]:
                # 护垫的表层特点、披肩的厚度均为可自填的选填项，手填时使用空编号。
                resolved.append({"value_id": "", "value_name": name, "diy_type": 1,
                                 "measure_info": None, "tags": None})
            else:
                # 必填材质（如 PE）与旧表单继续沿用影刀新建属性的编号 0。
                resolved.append({"value_id": "0", "value_name": name,
                                 "diy_type": 1 if diy in (None, "", 0, "0", False) else diy})
        return resolved

    def _fill_measure_or_values(definition, composition, values, *, material_alias=False):
        """成分映射优先拼 measure_info；否则走枚举/DIY。"""
        if material_alias:
            _check_material_alias(definition, values, composition)
        if composition:
            # 构造器内部会解析一次原始下发的模板，提前展开会导致再次解析时丢失模块 ID。
            return build_measure_property_values(composition, template=definition)
        return resolve_values(definition, [(name, None) for name in values])

    # 飞书简称可能是内部素材名。先按业务优先级选来源，避免依赖 JSON 字段顺序。
    name_source = next((
        key for key in ("产品名称", "产品简称", "产品简称__")
        if any(v.strip() for v in normalize_attr_value((attrs or {}).get(key)))
    ), None)
    for key, raw in (attrs or {}).items():
        label = str(key).strip()
        if label in metadata:
            continue
        if name_source and label in aliases and label != name_source:
            continue
        # 先确认当前表单有该属性，再校验内容，避免空的飞书父记录触发商品错误。
        matches = by_label.get(aliases.get(label, label), [])
        if not matches:
            continue
        if len(matches) > 1:
            errors.append(f"属性「{label}」无法唯一匹配当前类目字段")
            continue
        definition = matches[0]
        values = [value.strip() for value in normalize_attr_value(raw) if value.strip()]
        try:
            composition = _property_composition(definition, raw, values)
        except ValueError as exc:
            # 明确填写的成分表有误时禁止退回自定义文本或改用“材质”替代。
            return {}, [*errors, str(exc)]
        if not values and composition is None:
            if raw not in (None, "", [], {}) and not (isinstance(raw, str) and not raw.strip()):
                errors.append(f"属性「{label}」无法从任务参数读取有效值")
            continue
        pid = definition["id"]
        filled = _fill_measure_or_values(definition, composition, values)
        if composition and not filled:
            errors.append(f"属性「{label}」的成分映射无法生成度量值")
            continue
        if pid in result and result[pid] != filled:
            errors.append(f"属性「{label}」在任务中存在冲突值")
        elif filled:
            result[pid] = filled

    for key, values in (explicit or {}).items():
        pid = str(key)
        if pid in omitted:
            continue
        if pid not in by_id or not isinstance(values, list) or not values or any(not isinstance(value, dict) for value in values):
            errors.append(f"类目属性 ID {pid} 在当前 schema 中无有效定义或取值")
            continue
        # 预填若已是 measure_info 行，直接采用（占比仍规范成小数）。
        if all(isinstance(value.get("measure_info"), dict) for value in values):
            composition = {}
            for value in values:
                info = value.get("measure_info") or {}
                modules = info.get("values") or []
                fiber = ""
                pct = ""
                for module in modules:
                    if not isinstance(module, dict):
                        continue
                    if module.get("unit_name") or module.get("unit_id"):
                        pct = str(module.get("value") or "")
                    elif not fiber:
                        fiber = str(module.get("value") or "")
                if fiber and pct:
                    composition[fiber] = pct
            filled = (
                build_measure_property_values(composition, template=by_id[pid])
                if composition
                else list(values)
            )
        else:
            composition = None
            if len(values) == 1:
                raw = str(values[0].get("value_name") or "").strip()
                try:
                    composition = _property_composition(by_id[pid], raw, [raw])
                except ValueError as exc:
                    return {}, [*errors, str(exc)]
            if composition:
                filled = build_measure_property_values(composition, template=by_id[pid])
            else:
                filled = resolve_values(by_id[pid], [
                    (str(value.get("value_name") or "").strip(), str(value.get("value_id") or ""))
                    for value in values
                ])
        if pid in result:
            if sorted(
                (v.get("value_id"), v.get("value_name")) for v in result[pid]
            ) != sorted(
                (v.get("value_id"), v.get("value_name")) for v in filled
            ):
                errors.append(f"属性「{by_id[pid]['label']}」的预填值与上架属性不一致")
        elif filled:
            result[pid] = filled

    # 飞书模板与最终推荐类目可能不同。先处理全部同名项和显式 ID，再单向补缺，
    # 防止“材质”覆盖“面料材质”，也不把包装材质、面层材质等近似名称混用。
    prefilled = schema_prefilled_properties(schema_body)
    for pid, definition in by_id.items():
        if not definition.get("required") or pid in result:
            continue
        if (definition["label"].strip() == "面料材质" and "材质" not in by_label
                and len(by_label["面料材质"]) == 1):
            raw = (attrs or {}).get("材质")
            values = [value.strip() for value in normalize_attr_value(raw) if value.strip()]
            if values or parse_composition_map(raw):
                try:
                    composition = _property_composition(definition, raw, values)
                    filled = _fill_measure_or_values(definition, composition, values, material_alias=True)
                except ValueError as exc:
                    errors.append(str(exc))
                    continue
                if filled:
                    result[pid] = filled
                    continue
        # 必填校验早于提交前的选填补全。仅接受最终表单中能核实的整组预填，
        # 避免把过期选项降级为自定义值，或将度量属性误作普通文本。
        rows = prefilled.get(pid)
        if rows and definition["label"] not in _COSMETIC_LABELS:
            options = definition["options"]
            if options and all(any(
                opt["value_name"].strip() == row["value_name"]
                and opt["value_id"] not in ("", "0", "None")
                and row["value_id"] in ("", "0", opt["value_id"])
                for opt in options
            ) for row in rows) and not any(row.get("measure_info") for row in rows):
                result[pid] = resolve_values(definition, [(r["value_name"], r["value_id"]) for r in rows])
                continue
            if not options and definition["ui_type"] == "text" and all(
                not row.get("measure_info") and row["value_id"] in ("", "0") for row in rows
            ):
                result[pid] = rows
                continue
        # 所有类目仅在必填季节缺失时补四季通用，编号必须由当前表单唯一确定。
        if definition["label"] == "适用季节":
            season_ids = [opt["value_id"] for opt in definition["options"]
                          if opt["value_name"].strip() == "四季通用" and opt["value_id"].isdecimal()
                          and int(opt["value_id"]) > 0]
            if len(season_ids) == 1:
                result[pid] = resolve_values(definition, [("四季通用", season_ids[0])])
                continue
        errors.append(f"必填属性「{definition['label']}」缺少可提交的值")
    return result, errors


def _detail_image_paths(folder: Path, first, main_paths: list[Path]) -> list[Path]:
    """详情切片排除混放的主图，再把约定的电脑首图放在第一位。"""
    main_files = {path.resolve() for path in main_paths}
    slices = [path for path in list_images(folder) if path.resolve() not in main_files]
    return ensure_first(slices, first)



def _publish_after_sale(field):
    """保留最终类目表单的售后承诺。寄修时长由店铺表单决定，不能给所有商品承诺 90 天。"""
    sale = {
        "quality_problem_return": {"option_id": None, "selected": True},
        "supply_day_return_selector": {"option_id": "7-1", "selected": True},
    }
    sale.update(field.get("value") or {})
    for item in field.get("items") or []:
        key = item.get("id")
        if item.get("available") is False or item.get("hidden"):
            sale.pop(key, None)
            continue
        # disabled 的选中值是平台锁定的保障，仍需随表单提交。
        if key in ("three_guarantees", "fix_duration") and item.get("required"):
            choice = sale.get(key) or {}
            if not choice.get("selected") or not choice.get("option_id"):
                raise ValueError(f"必填售后服务「{item.get('label') or key}」缺少平台默认值，请核对店铺售后设置")
    return sale


def _publish_reduce_type(field):
    """两份提交包均选择付款减库存。仅在平台允许切换且提供该选项时覆盖下单减库存。"""
    default = str(field.get("value") or "2")
    if field.get("disabled") or field.get("hidden") or field.get("available") is False:
        return default
    for option in field.get("options") or []:
        if str(option.get("value")) == "2" and not option.get("disabled") and option.get("available") is not False:
            return "2"
    return default


def _resolve_detail_prettify_uri(
    product: dict[str, Any], schema_defaults: dict[str, Any]
) -> str | None:
    """取详情装修 token（``detail_prettify_uri``），没有就返回 None。

    优先级：payload 显式 >>> getSchema 下发的 model 默认值。
    知识点：抖店「装修详情」在提交体里是 ``detail_prettify_uri.value``，
    形如 ``detail_prettify_<md5>_<rand>``；它和 ``description`` HTML 并存，
    平台优先用装修产物渲染详情页，审核也按装修产物取图。
    """
    explicit = str(product.get("detail_prettify_uri") or "").strip()
    if explicit:
        return explicit
    default = schema_defaults.get("detail_prettify_uri")
    if isinstance(default, str) and default.strip():
        return default.strip()
    return None


def _create_band_template(pub, execute_js, context, out_dir, skus, detail_urls):
    """按护脐带抓包创建本次发布专用的尺码推荐表，模板与图片均属于当前店铺。"""
    import base64  # 解码浏览器 Canvas 返回的 JPEG，交给现有素材上传接口。
    from decimal import Decimal  # 最低售价在模板上下文中按分传递，避免浮点截断。
    from taskhub_gateway.lease import ensure_lease  # 领单失效后不能继续创建店铺资源。

    if execute_js is None:
        raise ValueError("生成护脐带尺码图需要当前抖店发布页，请连接自动化浏览器")
    ensure_lease()
    # 只复用该款抓包的推荐数据。图片和两份 JSON 共用同一行，避免图文不一致。
    specs = {"身高(cm)": "50", "体重(斤)": "4"}
    front = dict(title="尺码推荐", desc="", tempName="", headerName="尺码",
                 configTable=[{"size": "均码", "specMap": specs}], selectedSpecs=list(specs),
                 specOptions=list(specs), selectedSize=["均码"], selectedSizeSpecValMap={})
    data = dict(title="尺码推荐", sub_title="", selected_size=["均码"], selected_specs=list(specs),
                config={"均码": specs}, selected_size_spec_val_map={})
    # 在内存中绘制，无须打开新页面，也不复用抓包中的素材地址。
    chart = execute_js("""() => {
        const table = """ + json.dumps(front, ensure_ascii=False) + """;
        const c = document.createElement('canvas');
        c.width = 1125; c.height = 396;
        const g = c.getContext('2d');
        g.fillStyle = '#fff'; g.fillRect(0, 0, c.width, c.height);
        g.fillStyle = '#eef2f6'; g.fillRect(24, 130, 1077, 110);
        g.textAlign = 'center'; g.fillStyle = '#182332';
        g.font = 'bold 44px sans-serif'; g.fillText(table.title, 562, 83);
        g.font = '36px sans-serif';
        const row = table.configTable[0];
        [table.headerName, ...table.selectedSpecs].forEach((name, i) => {
            g.fillText(name, 204 + i * 359, 198);
            g.fillText(i ? row.specMap[name] : row.size, 204 + i * 359, 322);
        });
        return c.toDataURL('image/jpeg', 0.95).split(',')[1];
    }""")
    path = out_dir / "size_recommend.jpg"
    path.write_bytes(base64.b64decode(chart, validate=True))
    url, = _upload_paths(pub, [path], "尺码推荐图")
    ctx = {k: context[k] for k in TOP_LEVEL_CONTEXT_KEYS
           if k in context and k not in ("token", "n_token", "version", "operation_list")}
    feature = dict(ctx.get("feature") or {})
    feature.update(description_imgs=json.dumps(detail_urls[:1]), more_materials="[]",
                   min_sku_price=str(int(min(Decimal(str(s["price"])) for s in skus) * 100)))
    ctx.update(operation_type="normal", category_id="1000009587", feature=feature)
    payload = dict(template_name="", template_type="size_info", is_shareable=False, is_commit=False,
                   category_id=ctx["category_id"], context=ctx, image=dict(url=url, width=1125, height=396),
                   component_front_data=json.dumps(front, ensure_ascii=False),
                   component_data=json.dumps(data, ensure_ascii=False), **pub._common_body_fields())
    ensure_lease()
    result = signed_json_post(execute_js, "/product/tproduct/addTemplate", payload,
                              query_params_without_sign(pub.client))
    tid = str((result.get("data") or {}).get("template_id") or "")
    if not tid.isdecimal() or int(tid) <= 0:
        raise ValueError("抖店未返回有效尺码模板编号")
    return tid


def _build_publish_specs(plan: _SpecPlan, skus, images):
    """先按飞书原名绑定规格图，再按最终表单填入标准选项、计量值或自由组。"""
    groups, _ = build_spec_detail(
        spec_name=plan.name, values=[str(sku["name"]) for sku in skus], value_images=images,
    )
    group, default = groups
    # 同一毫秒内的随机尾数可能相同。只用首个组号作起点，在本次表单内顺序分配，
    # 不依赖进程全局计数器。平台指定的计量组号必须原样保留，且不能再分给规格值。
    base = int(group["id"])
    group["id"] = plan.measure_group_id or group["id"]
    base = max(base, int(group["id"])) if str(group["id"]).isdecimal() else base
    if plan.cp_id is not None:
        group["cp_id"] = plan.cp_id
        for value, fields in zip(group["spec_values"], plan.values, strict=True):
            value.update(fields)
    if plan.custom_group or plan.measure_group_id is not None:
        group.pop("invalid", None)
    elif plan.cp_id is not None:
        default["invalid"] = True

    # 商家编码、价格、图片始终跟随原行。cpv_id=0 可重复，SKU 引用的是临时 id。
    value_ids = []
    for index, value in enumerate(group["spec_values"], 1):
        value["id"] = str(base + index)
        value_ids.append(value["id"])
    second_id = str(base + len(value_ids) + 1)
    shared_id = str(base + len(value_ids) + 2)
    if plan.shared_pack:
        second = {"id": second_id, "cp_id": 5116, "name": "商品规格",
                  "spec_values": [{**plan.shared_pack, "id": shared_id}]}
    elif plan.shared_size:
        second = {"id": second_id, "name": plan.shared_size.name, "cp_id": plan.shared_size.cp_id,
                  "spec_values": [{"name": "均码", **plan.shared_size.values[0], "id": shared_id}]}
    else:
        # 默认组是页面占位，不参与 SKU 组合，但仍须与所有真实组和值错开编号。
        default["id"] = second_id
        default["spec_values"][0]["id"] = shared_id
        return (groups if plan.include_default else [group]), value_ids
    return [group, second], [[value_id, shared_id] for value_id in value_ids]


def _build_publish_sku_rows(skus, value_ids, spec_urls):
    """按规格项 ID 组 SKU，按规格名找已上传的图片，避免按图片顺序绑错。"""
    rows = []
    seen = {}
    for sku, value_id in zip(skus, value_ids, strict=True):
        # 多维 SKU 允许共用第二维，只检查按规格组顺序排列的完整引用。
        ids = value_id if isinstance(value_id, list) else [value_id]
        key = tuple(ids)
        if key in seen:
            raise ValueError(f"SKU规格重复：「{seen[key]}」与「{sku['name']}」引用了同一规格组合")
        seen[key] = sku["name"]
        url = spec_urls.get(str(sku["name"]))
        # 飞书读取价格时统一转为浮点数。影刀按元提交整数文本，含角分的价格保留原精度。
        price = sku["price"]
        if isinstance(price, float) and price.is_integer():
            price = int(price)
        rows.extend(build_sku_detail(
            price=price,
            stock=int(sku.get("stock") or 0),
            spec_detail_ids=ids,
            sku_pic=[url] if url else None,
            extra={"code": sku["code"]} if sku.get("code") else None,
        ))
    return rows


# 影刀成功包（2026-12-14 本色刀纸 / 待产用品 1000005946）的 ``model`` 顶层键。
# 用途：提交前自检——我们少发的键往往就是“审核不通过 / 数据异常”的根因，
# 多发的键（如旧版 market_price）则可能触发额外的价格校验。
YINGDAO_MODEL_KEYS: tuple[str, ...] = (
    "after_sale",
    "ai_spec_assistant",
    "alli_promotion_plan_switch",
    "area_stock_switcher",
    "category_properties",
    "delivery_delay_day",
    "description",
    "detail_prettify_uri",
    "field_appeals",
    "freight_id",
    "goods_category",
    "goods_category_appeal",
    "interest_free_activity",
    "interest_free_activity_id",
    "interest_free_open",
    "main_image_three_to_four",
    "pickup_method",
    "pic",
    "presell_type",
    "product_type",
    "published_warning_alerts",
    "qualification",
    "reduce_type",
    "reference_price_enable",
    "short_product_name",
    "sku_detail",
    "spec_detail",
    "start_sale_type",
    "support_c_preview",
    "title",
    "title_prefix",
    "title_suffix",
    "title_use_brand_name",
    "white_background_pic",
)


def _check_model_vs_yingdao(model: dict[str, Any], *, report: dict[str, Any]) -> None:
    """把当前 model 顶层键与影刀基线对比，结果写进 report（不阻断提交）。

    为什么不直接 raise：``detail_prettify_uri`` / ``interest_free_activity_id``
    这类键依赖平台实时下发，拿不到时宁可少发也不能瞎填；用 warn 让人能看到
    “本次和影刀包差在哪”，再去判断是不是审核失败原因。
    """
    present = set(model)
    baseline = set(YINGDAO_MODEL_KEYS)
    missing = [key for key in YINGDAO_MODEL_KEYS if key not in present]
    extra = sorted(present - baseline)
    report["model_diff"] = {"missing": missing, "extra": extra}
    if missing:
        report["warn"].append("与影刀包相比缺少 model 字段: " + "、".join(missing))
    if extra:
        report["warn"].append("影刀包没有的 model 字段: " + "、".join(extra))
    if not missing and not extra:
        report["ok"].append("model 顶层字段与影刀成功包完全一致")


def _check_property_coverage(
    definitions: list[dict[str, Any]],
    category_properties: dict[str, Any] | None,
    *,
    report: dict[str, Any],
) -> None:
    """列出当前 schema 里“有定义但我们没提交”的属性名。

    影刀会把手填属性 + 属性模版里的字段都带上；我们只吃 ``上架属性``，
    所以这里能直接暴露“飞书漏填/字段名对不上”的属性，无需等审核回执。
    """
    filled = set((category_properties or {}).keys())
    blank = [
        item["label"]
        for item in definitions
        if item.get("id") and item["label"] and item["id"] not in filled
    ]
    report["properties_blank"] = blank
    if blank:
        head = "、".join(blank[:12])
        tail = f" 等 {len(blank)} 项" if len(blank) > 12 else ""
        report["warn"].append(f"类目属性未提交: {head}{tail}")


def _looks_like_sku_pic_unsupported(text: Any) -> bool:
    """识别 ``10013 不支持设置SKU图``（与通道风控 10013 文案区分）。"""
    compact = str(text or "").replace(" ", "")
    return "不支持设置SKU图" in compact


def _sku_detail_rows(model: dict[str, Any]) -> list[dict[str, Any]]:
    """取出 wrap_values 后的 ``sku_detail`` 行列表（可写回同一对象）。"""
    raw = model.get("sku_detail")
    if isinstance(raw, dict) and isinstance(raw.get("value"), list):
        return raw["value"]
    if isinstance(raw, list):
        return raw
    return []


def _strip_sku_pics_from_model(model: dict[str, Any]) -> int:
    """从提交 model 去掉各 SKU 的 ``sku_pic``，返回去掉条数。"""
    removed = 0
    for row in _sku_detail_rows(model):
        if not isinstance(row, dict) or "sku_pic" not in row:
            continue
        row.pop("sku_pic", None)
        removed += 1
    return removed


def _spec_image_size_errors(paths: list[Path]) -> list[str]:
    """影刀 process46 按真实像素逐张检查规格图必须是正方形。"""
    errors = []
    for path in paths:
        try:
            width, height = read_image_size(path)
        except (OSError, ValueError):
            errors.append(f"规格图无法读取尺寸: {path.name}")
            continue
        if width <= 0 or width != height:
            errors.append(f"规格图尺寸不符合1:1要求: {path.name} 实际={width}x{height}")
    return errors


def _upload_paths(
    pub: ProductPublisher,
    paths: list[Path],
    label: str,
    *,
    on_each: Any | None = None,
) -> list[str]:
    """按素材顺序同步上传，每张校验完成后直接继续。

    ``on_each(latest_url, urls_so_far)``：每张成功后回调（图检 / 标题检）。
    """
    # 单张调用不会进入公共客户端的批间休眠。每次确认唯一 URL 后再回调，
    # 保证图片顺序与 SKU 一一对应，上传或图检失败时也不会提前发送后续素材。
    urls: list[str] = []
    for path in paths:
        got = pub.batch_upload_images([str(path)]).get("urls") or []
        if len(got) != 1:
            raise RuntimeError(f"{label} {path.name} 上传数不匹配: want=1 got={len(got)}")
        urls.append(got[0])
        if on_each is not None:
            on_each(got[0], list(urls))
    return urls


def _web_controls(product, asset, folders, field, sale, skus=(), *, schema=None, model=None):
    """仅把明确提供的业务值和素材交给网页。资质子目录名必须与页面控件一一对应。"""
    media = {}
    def collect(label, directory, video=False):
        if not directory.is_dir():
            return
        if not directory.resolve().is_relative_to(asset.resolve()):
            raise ValueError("网页素材目录越界")
        files = sorted(p for p in directory.iterdir() if p.is_file() and not p.name.startswith("."))
        if not files:
            return
        allowed = {".mp4", ".mov", ".m4v"} if video else {".jpg", ".jpeg", ".png", ".webp"}
        if any(p.suffix.lower() not in allowed or not p.resolve().is_relative_to(asset.resolve()) for p in files):
            raise ValueError(f"{label}素材格式或路径不符合要求")
        if (video and len(files)!=1) or label in media:
            raise ValueError(f"{label}素材来源不唯一")
        media[label] = list(map(str, files))

    collect("主图视频", asset / folders.get("video", "主图/主图视频"), True)
    if "video" not in folders:
        collect("主图视频", asset / "主图视频", True)
    collect("包装标签图", asset / folders.get("label", "包装标签图"))
    qualification = asset / folders.get("qualification", "商品资质")
    collect("商品资质", qualification)
    if qualification.is_dir():
        for path in qualification.iterdir():
            if path.is_dir():
                if path.name in ("主图", "主图视频", "包装标签图", "白底图", "商品详情", "商品资质"):
                    raise ValueError("资质子目录名与其他素材区冲突")
                collect(path.name, path)
    services = []
    for item in field.get("items") or []:
        key = item.get("id")
        choice = sale.get(key)
        if not isinstance(choice, dict) or "selected" not in choice:
            continue
        option = choice.get("option_id")
        labels = [o.get("label") for o in item.get("options") or [] if str(o.get("value")) == str(option)]
        services.append(dict(key=key, label=item.get("label") or key, selected=choice["selected"],
                             option=option, text=labels[0] if len(labels)==1 else None, locked=item.get("disabled")))
    # 售后默认值有时只有 value 没有 items。此时只核对已选状态，不能自动作出承诺。
    known = {item["key"] for item in services}
    if not field.get("hidden") and field.get("available") is not False:
        for key, choice in sale.items():
            if key in known or not isinstance(choice, dict) or not choice.get("selected"):
                continue
            label = {"quality_problem_return":"质量问题退货", "supply_day_return_selector":"七天无理由退货"}.get(key, key)
            services.append(dict(key=key, label=label, selected=True, option=choice.get("option_id"),
                                 text=None, locked=True, unlisted=schema is not None and "after_sale" not in schema))
    else:
        services.clear()
    fields = {}
    for key in ("商品状态", "商品条码", "商品货号"):
        value = _attr_text(product, key)
        if value:
            fields[key] = [value]
    # 多份资质按控件名分组，证书字段只允许在对应资质区操作。
    certificates = product.get("商品资质") or {}
    if not isinstance(certificates, dict):
        raise ValueError("商品资质需按页面资质名称分组")
    for label, record in certificates.items():
        if not isinstance(record, dict) or not record or set(record)-{"证书编号","发证机构","有效期","有效期开始","有效期结束"}:
            raise ValueError("资质字段不明确，请核对证书编号、发证机构和有效期")
        for key, value in record.items():
            if key=="有效期":
                if not isinstance(value,list) or len(value)!=2 or not all(isinstance(v,str) and v.strip() for v in value):
                    raise ValueError("资质有效期须提供起止日期")
            elif not isinstance(value,str) or not value.strip():
                raise ValueError("资质明细必须提供非空文本")
    delivery_mode = _attr_text(product, "发货模式") or "现货"
    if delivery_mode not in ("现货", "预售"):
        raise ValueError("发货模式需明确选择现货或预售")
    if delivery_mode=="预售":
        presale = _attr_text(product, "预售发货时间")
        if not presale:
            raise ValueError("预售商品必须提供预售发货时间")
        fields["预售发货时间"] = [presale]
    if fields.get("商品状态")==["定时上架"]:
        scheduled = _attr_text(product, "定时上架时间")
        if not scheduled:
            raise ValueError("定时上架必须提供上架时间")
        fields["定时上架时间"] = [scheduled]
    if product.get("send_market_price"):
        fields["市场价"] = [str(max(float(row["price"]) for row in skus))]
    weight = _attr_text(product, "重量")
    unit = _attr_text(product, "重量单位")
    if unit and not weight:
        raise ValueError("提供重量单位时必须填写重量")
    if weight:
        parsed = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(kg|g|千克|公斤|克)?", weight, re.I)
        if not parsed or float(parsed[1])<=0 or (unit and parsed[2] and unit!=parsed[2]):
            raise ValueError("重量数值或单位不明确")
        weight, unit = parsed[1], unit or parsed[2]
        if not unit:
            raise ValueError("重量缺少单位")
    # 例如 start_sale_type=0 在不同表单未必显示相同文案。只有本类目的选项能解释编号。
    optional = {}
    toggles = {}
    locked_switches = []
    for key in ("start_sale_type", "pickup_method", "product_type", "interest_free_open", "support_c_preview"):
        definition = (schema or {}).get(key) or {}
        label = definition.get("label")
        value = ((model or {}).get(key) or {}).get("value")
        if not label or value is None or definition.get("hidden") or definition.get("available") is False:
            continue
        if key=="start_sale_type" and "商品状态" in fields:
            continue
        if isinstance(value, bool):
            if key!="support_c_preview" or definition.get("value")==value:
                toggles[label] = value
                if definition.get("disabled"):
                    locked_switches.append(label)
            continue
        options = [choice["label"] for choice in definition.get("options") or []
                   if choice.get("label") and str(choice.get("value"))==str(value)]
        if len(options)==1 and label not in fields:
            optional[label] = dict(values=options, locked=bool(definition.get("disabled")))
    return dict(media=media, services=services, fields=fields, weight=weight, unit=unit, certificates=certificates,
                delivery_mode=delivery_mode,
                optional=optional, toggles=toggles, locked_switches=locked_switches)


def _web_matrix(body, product, skus):
    """用飞书原始列建立组合，规格值内允许连字符，不能拆展示名反推。"""
    template = product.get("规格模板_list") or {}
    names = product.get("规格参数名") or []
    rows = []
    for sku in skus:
        leaf = template.get(sku["name"], {}) if isinstance(template, dict) else {}
        axis = sku.get("specs")
        if axis is not None and not isinstance(axis, dict):
            raise ValueError("SKU 的 specs 应为规格名到规格值的映射")
        if axis is None:
            axis = {}
            for i in range(1, 4):
                value = str(leaf.get(f"规格参数{i}-选择") or "").strip()
                if not value:
                    continue
                key = leaf.get(f"规格参数{i}-名称") or (names[i-1] if isinstance(names, list) and len(names)>=i else "")
                if not key and i == 1:
                    key = _spec_name_from_product(product, skus)
                if not key or key in axis or len(axis) != i-1:
                    raise ValueError("多维规格缺少连续且唯一的参数名")
                axis[key] = value
        rows.append(axis)
    if not any(len(row)>1 for row in rows):
        return None
    keys = list(rows[0])
    if any(set(row)!=set(keys) for row in rows):
        raise ValueError("各 SKU 规格维度不一致")
    combos = [tuple(str(row[k] or "").strip() for k in keys) for row in rows]
    if len(set(combos)) != len(rows) or any(not all(c) for c in combos):
        raise ValueError("销售规格组合重复或为空")
    groups, columns, plans = [], [], []
    # 每轴复用平台权限、计量和标准值规则，次轴不要求重复上传首轴图片。
    for index, key in enumerate(keys):
        values = list(dict.fromkeys(c[index] for c in combos))
        images = set(values) if index else {c[0] for c,sku in zip(combos, skus) if sku.get("_spec_path") and Path(sku["_spec_path"]).is_file()}
        plan = _check_category_specs(body, key, values, images, product=product, other_axes=set(keys)-{key})
        if (plan.shared_size and plan.shared_size.name not in keys) or (plan.shared_pack and "商品规格" not in keys):
            raise ValueError("请在多维模板中明确填写必填尺码或包装规格")
        group = _build_publish_specs(plan, [{"name": v} for v in values], {})[0][0]
        if any(g["name"] == group["name"] for g in groups):
            raise ValueError("多个规格维度映射到了同一组")
        # 此模型只在网页降级路径使用，临时引用必须跨轴唯一。
        group["id"] = plan.measure_group_id or str(index+1)
        for j, item in enumerate(group["spec_values"], 1):
            item["id"] = str(100000*(index+1)+j)
        groups.append(group)
        plans.append(plan)
        columns.append(dict(zip(values, group["spec_values"], strict=True)))
    mapped, ids = [], []
    for sku, combo in zip(skus, combos):
        items = [col[v] for col,v in zip(columns, combo)]
        mapped.append({**sku, "axes": [item["name"] for item in items]})
        ids.append([item["id"] for item in items])
    if len({tuple(item["axes"]) for item in mapped}) != len(mapped):
        raise ValueError("标准规格组合重复")
    return plans[0], groups, ids, mapped


def _spec_name_from_product(product: dict[str, Any], skus: list[dict[str, Any]]) -> str:
    names = product.get("规格参数名")
    if isinstance(names, list) and names:
        return str(names[0])
    if isinstance(names, str) and names:
        return names
    if skus and skus[0].get("规格参数1-名称"):
        return str(skus[0]["规格参数1-名称"])
    return str(product.get("spec_name") or "规格")


def publish_product(
    product: dict[str, Any],
    *,
    client: DoudianClient | None = None,
    session_path: str | Path | None = None,
    cookie: Any = None,
    asset_dir: str | Path | None = None,
    ms_token: str | None = None,
    a_bogus: str | None = None,
    csrf_token: str | None = None,
    fx_token: str | None = None,
    config: dict[str, Any] | None = None,
    freight_name_map: dict[str, int] | None = None,
    execute_js: ExecuteJs | None = None,
    refresh_sign: RefreshSign | None = None,
    do_submit: bool = True,
    browser_submit: bool = False,
    include_sku_pic: bool = False,
    report_dir: str | Path | None = None,
    limits: dict[str, int] | None = None,
    anti_risk: AntiRiskConfig | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """完整上架；返回报告 dict（含 ok/warn/block）。

    :param product: 飞书/影刀「当前商品」或精简 PRODUCT 字典
    :param execute_js: 非空则 getSchema/提交走浏览器现签（推荐）
    :param include_sku_pic: 旧版自由规格可额外写 sku_pic，平台规格只写 spec_values.img_url。
    :param do_submit: False 只拼 model 不提交
    :param anti_risk: 防风控配置；None 则读环境变量默认
    """
    risk_cfg = (
        anti_risk
        if isinstance(anti_risk, AntiRiskConfig)
        else load_anti_risk_config(
            anti_risk if isinstance(anti_risk, dict) else None
        )
    )
    report: dict[str, Any] = {
        "ok": [],
        "warn": [],
        "block": [],
        "title": product.get("链接长标题")
        or product.get("title")
        or product.get("销售产品"),
        "link_no": product.get("链接编号"),
    }
    lim = {
        "pc": 5,
        "phone": 5,
        "white": 1,
        "detail": 40,
        **(limits or {}),
        **(product.get("limits") or {}),
    }
    folders = {**DEFAULT_FOLDERS, **(product.get("folders") or {})}

    asset = resolve_asset_dir(product, asset_dir)
    if not (asset / folders["pc"]).is_dir():
        # 传进来的可能是「上架文件夹」这类父目录，里面并存多个产品的同结构素材包。
        # 必须按产品名收口；选不唯一就报错，绝不静默取第一个（会串素材）。
        try:
            asset = find_asset_root(
                asset, folders["pc"], names=asset_name_hints(product)
            )
        except AssetError as exc:
            report["block"].append(str(exc))
            report["hint"] = "一次只保留一个产品的素材，或让外层目录名带上产品名"
            dump_report(report, report_dir or ".")
            return report
    report["asset_dir"] = str(asset)
    if not asset.is_dir():
        report["block"].append(f"素材目录不存在: {asset}")
        dump_report(report, report_dir or ".")
        return report

    # ---- Session / Client ----
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    if client is None:
        if cookie is not None and cookie != "":
            try:
                path, _, clist = ensure_session_from_cookie(
                    cookie, session_path=path
                )
                report["ok"].append(
                    f"Session 已写入（sessionid 已识别，共 {len(clist)} 条）"
                )
            except Exception as exc:  # noqa: BLE001
                report["block"].append(
                    f"导入 Cookie 失败: {type(exc).__name__}: {exc}"
                )
                dump_report(report, report_dir or ".")
                return report
        client = DoudianClient()
        try:
            client.load_session(path)
        except (OSError, ValueError) as exc:
            report["block"].append(f"load_session 失败: {exc}")
            dump_report(report, report_dir or ".")
            return report

    inject_risk(
        client,
        ms_token=ms_token,
        a_bogus=a_bogus,
        csrf_token=csrf_token,
        fx_token=fx_token,
    )
    if not (
        client._risk_params.get("msToken") and client._risk_params.get("a_bogus")
    ):
        # 浏览器现签时传图仍可能需要签；至少 warn
        report["warn"].append(
            "msToken/a_bogus 未注入完整：传图可能失败；"
            "getSchema/提交若提供了 execute_js 则可页内现签"
        )
    else:
        report["ok"].append("风控参数已注入")

    pub = ProductPublisher(client)
    out_dir = Path(report_dir) if report_dir else (
        asset.parent if asset.parent.is_dir() else asset
    )

    def _maybe_refresh(stage: str) -> None:
        if refresh_sign is None:
            return
        try:
            got = refresh_sign() or {}
            inject_risk(
                client,
                ms_token=got.get("msToken") or got.get("ms_token"),
                a_bogus=got.get("a_bogus"),
            )
            report["ok"].append(f"已刷新签名@{stage}")
        except Exception as exc:  # noqa: BLE001
            report["warn"].append(f"刷新签名失败@{stage}: {exc}")

    # ---- 1) 类目 ----
    # 兼容影刀飞书字段与精简 PRODUCT.category
    cat_names = category_names_from_product(product)
    # 影刀完整路径优先使用“>”。类目名本身也可能带斜杠，不能把它误拆成额外一级。
    full_path = str(product.get("完整类目") or "").strip()
    for separator in (">", "／", "/"):
        if separator in full_path:
            parts = [part.strip() for part in full_path.split(separator)]
            if len(parts) in (3, 4) and all(parts):
                cat_names = parts
            break
    if len(cat_names) < 3 and isinstance(product.get("category"), (list, tuple)):
        cat_names = [str(x) for x in product["category"]]
    # 飞书已指定完整路径时，搜索的近似结果也不能用来申请或直接发布。
    goods_cat = {}
    if len(cat_names) >= 3:
        try:
            resolved = resolve_category_by_names(client, *cat_names[:4])
            # 店铺类目树可能省略 level，解析器返回的 path 已按父子顺序排列。
            path = [{**node, "level": level} for level, node in enumerate(resolved["path"], 1)]
            goods_cat = goods_category_from_resolve({**resolved, "path": path})
        except (ProductApiError, ValueError):
            report["block"].append("飞书完整类目无法解析，请核对类目路径和店铺资质")
        else:
            actual = [goods_cat.get(f"{level}_cname") for level in ("first", "second", "third", "fourth")]
            if [name for name in actual if name] != cat_names:
                report["block"].append("店铺可选类目与飞书完整类目不一致，请核对路径")
        if report["block"]:
            dump_report(report, out_dir)
            return report
    report["feishu_category"] = goods_cat

    # 预售与定时会改变销售承诺。接口路径只实现了现货，不能在接口首提时忽略显式要求。
    if do_submit and not browser_submit and (
            _attr_text(product, "发货模式") not in ("", "现货") or _attr_text(product, "商品状态")=="定时上架"):
        report["block"].append("预售或定时上架需先配置该店使用网页渠道")
        dump_report(report, out_dir)
        return report

    # ---- 2) 运费：优先 getFreightTemplateList 按名匹配；再本地映射；options 作回退 ----
    expect_freight = str(
        product.get("运费模版") or product.get("运费模板") or product.get("freight_name_expect") or ""
    ).strip()
    if expect_freight:
        report["freight_name_expect"] = expect_freight

    freight_id: int | None = None
    freight_src = ""

    # 2a) 店内模板列表（主路径；无需 getSchema）
    try:
        if execute_js is not None:
            list_body = get_freight_template_list_via_browser(pub, execute_js)
            list_tag = "浏览器现签"
        else:
            _maybe_refresh("getFreightTemplateList")
            list_body = pub.get_freight_template_list()
            list_tag = "直连"
        list_opts = parse_freight_template_list(list_body)
        matched_id, matched_src = match_freight_id_from_options(
            expect_freight, list_opts
        )
        if matched_id is not None:
            freight_id = matched_id
            freight_src = f"list.{matched_src}"
            report["ok"].append(
                f"运费list({list_tag}) freight_id={freight_id} "
                f"via={freight_src} n={len(list_opts)}"
            )
            report["freight_options"] = list_opts
        else:
            report["warn"].append(
                f"运费list({list_tag}) 未匹配「{expect_freight or '(空)'}」；"
                f"templates={list_opts!r}"
            )
    except Exception as exc:  # noqa: BLE001
        report["warn"].append(f"getFreightTemplateList 失败: {exc}")

    # 2b) 本地映射 / 配置 / previewDetail
    if freight_id is None:
        def _preview_fb() -> int:
            return int(pub.resolve_freight_id(None))

        freight_id, freight_src = resolve_freight_id_safe(
            product,
            config=config,
            freight_name_map=freight_name_map,
            preview_fallback=_preview_fb,
            report=report,
        )
        if freight_id is None and product.get("freight_id") not in (None, ""):
            try:
                freight_id = int(product["freight_id"])
                freight_src = "product.freight_id"
            except (TypeError, ValueError):
                pass
        if freight_id is not None:
            report["ok"].append(
                f"运费(预解析) freight_id={freight_id} via={freight_src}"
            )

    if freight_id is None and not expect_freight:
        report["block"].append(
            "无法解析 freight_id。"
            "当前运费模版为空。"
            "请在飞书写「运费模版」名称，或配置 freight_id。"
        )
        dump_report(report, out_dir)
        return report
    if freight_id is None:
        report["warn"].append(
            f"运费仍为空，将在 getSchema 后用 options_load 再试「{expect_freight}」"
        )

    # ---- 3) 传图 ----
    pc = ensure_first(
        list_images(asset / folders["pc"]),
        product.get("主图首图_电脑_路径"),
    )
    phone = ensure_first(
        list_images(asset / folders["phone"]),
        product.get("主图首图_手机_路径"),
    )
    white = list_images(asset / folders["white"])
    # 规格图**始终**写进 spec_values[].img_url（影刀成功包就是这样）；
    # ``include_sku_pic`` 只控制要不要额外写 ``sku_detail.sku_pic``（部分类目 10013）。
    # 早期实现把两者绑在一起，默认 False 时连 img_url 一起丢了 —— 提交包看起来
    # 「规格没有图」，是审核侧能直接看到的差异。
    # 详情首图对齐影刀：影刀 description 的第一张就是电脑主图首图。
    # 单独调 pipeline（不经 prepare_product_assets）时 product 里没有
    # ``详情首图_路径``，这里用电脑首图兜底，避免详情少一张。
    detail_first = product.get("详情首图_路径") or (pc[0] if pc else None)
    detail = _detail_image_paths(
        asset / folders["detail"], detail_first, [*pc, *phone],
    )
    report["assets"] = {
        "pc": [p.name for p in pc],
        "phone": [p.name for p in phone],
        "white": [p.name for p in white],
        "detail_n": len(detail),
    }
    # 已知是图片但抖店不接受直传的后缀（webp/gif/…）：不阻断，但要让人看见
    # 「提交包里到底少了哪几张图」，否则就像白底图莫名缺失。
    unsupported: list[str] = []
    for key in ("pc", "phone", "white", "detail", "spec"):
        for path in list_unsupported_images(asset / folders[key]):
            unsupported.append(f"{folders[key]}/{path.name}")
    if unsupported:
        report["assets"]["unsupported"] = unsupported
        report["warn"].append(
            "以下图片后缀不支持上传（仅 jpg/jpeg/png），已忽略: "
            + "、".join(unsupported)
        )
    if len(pc) < 3:
        report["block"].append(
            f"电脑主图不足 3 张（{len(pc)}）dir={asset / folders['pc']}"
        )
        dump_report(report, out_dir)
        return report

    # 影刀 process46 检查整个目录，且比例无像素偏差，上传上限不影响校验范围。
    aspect_errors = validate_main_image_aspects(pc_paths=pc, phone_paths=phone, white_paths=white, tol=0)
    spec_files = list_images(asset / folders["spec"])
    aspect_errors.extend(_spec_image_size_errors(spec_files))
    if aspect_errors:
        report["block"].extend(aspect_errors)
        report["hint"] = (
            "请将电脑端主图、白底图和规格图裁成 1:1，手机端主图裁成 3:4 后再上架"
        )
        dump_report(report, out_dir)
        return report
    report["ok"].append(
        f"主图比例已核对：电脑{len(pc)}张 1:1"
        + (f"，手机{len(phone)}张 3:4" if phone else "（无手机主图）")
    )

    # 精简 PRODUCT.skus 或飞书规格模板
    if product.get("skus"):
        skus = list(product["skus"])
        for s in skus:
            if s.get("spec_pic") and not s.get("_spec_path"):
                sp = asset / folders["spec"] / str(s["spec_pic"])
                s["_spec_path"] = str(sp) if sp.is_file() else ""
    else:
        skus = build_skus_from_product(product, asset / folders["spec"])

    if skus:
        names = [str(sku["name"]) for sku in skus]
        pictured_names = {str(sku["name"]) for sku in skus if sku.get("_spec_path")}
        duplicates = sorted(name for name in pictured_names if names.count(name) > 1)
        if duplicates:
            report["block"].append(f"规格名重复，无法对应规格图：{'、'.join(duplicates)}")
            dump_report(report, out_dir)
            return report

    # 规格图「目录里有图但没绑上」是静默失败：提交包只是少 img_url。
    # 绑定已做同名 + 规范化两轮（全角/半角括号、空格、大小写），仍没绑上就提示。
    if spec_files:
        unmatched = [str(s["name"]) for s in skus if not s.get("_spec_path")]
        if unmatched:
            report["warn"].append(
                "以下规格未绑定规格图（需与「规格图」目录内文件名一致）: "
                + "、".join(unmatched)
            )

    # 直接提供的 SKU 可指向目录之外的规格图，这些图片也必须经过相同门禁。
    checked_specs = {path.resolve() for path in spec_files}
    extra_specs = {
        Path(sku["_spec_path"]).resolve() for sku in skus if sku.get("_spec_path")
    } - checked_specs
    spec_errors = _spec_image_size_errors(sorted(extra_specs))
    if spec_errors:
        report["block"].extend(spec_errors)
        dump_report(report, out_dir)
        return report

    # 标题：首张主图后标题敏感词 + getSchema 共用
    title = str(
        product.get("链接长标题")
        or product.get("title")
        or product.get("销售产品")
        or ""
    ).strip()

    def _make_image_hook(field: str):
        def _hook(latest_url: str, urls_so_far: list[str]) -> None:
            _soft_image_checks(
                pub,
                field=field,
                urls_so_far=urls_so_far,
                latest_url=latest_url,
                category_leaf_id=leaf_id,
                report=report,
            )

        return _hook

    def _fetch_schema(pic_urls: list[str], category_id, request_appeal: bool) -> dict[str, Any]:
        """首次打开表单时显式传类目，防止把目标编号提前写进切换前的表单。"""
        if execute_js is not None:
            body = get_schema_via_browser(
                pub,
                execute_js,
                category_leaf_id=category_id,
                title=title,
                pic_urls=pic_urls,
                category_appeal=request_appeal,
            )
            report["ok"].append("getSchema(浏览器现签) OK（首张主图后）")
        else:
            _maybe_refresh("getSchema")
            body = pub.get_schema(
                category_leaf_id=category_id,
                title=title,
                pic_urls=pic_urls,
                category_appeal=request_appeal,
            )
            report["ok"].append("getSchema(直连) OK（首张主图后）")
        return body

    uploaded: dict[str, Any] = {}
    schema_body: dict[str, Any] | None = None
    schema_ctx: dict[str, Any] | None = None
    pc_limit = pc[: int(lim["pc"])]
    try:
        _maybe_refresh("upload")
        # ---- 3a) 先传第一张电脑主图 → 标题敏感词 → getSchema ----
        if not pc_limit:
            raise RuntimeError("电脑主图为空，无法上传首图")
        first_pic = _upload_paths(
            pub,
            [pc_limit[0]],
            "电脑主图-首张",
        )
        uploaded["pic"] = list(first_pic)
        _soft_recommend_title(pub, first_pic[0], execute_js, report)
        # 首图与标题检查依赖最终类目，等选类完成后再执行。
        try:
            prediction = _soft_ai_recommend_category(
                pub, title=title, pic_urls=list(first_pic), report=report, execute_js=execute_js,
            )
            goods_cat, appeal = _select_publish_category(client, prediction, goods_cat, product=product)
            leaf_id = goods_cat["category_leaf_id"]
            report["goods_category"] = goods_cat
            original_id = report["feishu_category"].get("category_leaf_id")
            mode = "申请飞书类目" if appeal else "选用推荐类目"
            report["ok"].append(f"{mode} {leaf_id}，飞书原类目 {original_id}")
            _make_image_hook("pic")(first_pic[0], list(first_pic))
            _soft_title_badword(pub, title=title, category_leaf_id=leaf_id, report=report)
            report["goods_category_appeal"] = appeal
            source = None
            if appeal:
                try:
                    source = _choose_category(client, prediction, goods_cat)
                except _NoAvailableRecommendation:
                    # 全部推荐项未开通时没有可切换的旧表单，沿用直接申请目标类目的路径。
                    report["ok"].append("无可用推荐表单，直接申请飞书类目")
            if source:
                source_id = source["category_leaf_id"]
                old = _fetch_schema(list(first_pic), source_id, False)
                _check_category_schema(old, source_id, False)
                if execute_js is None:
                    _maybe_refresh("category_switch")
                schema_body = _switch_category_schema(pub, execute_js, old, leaf_id, title, list(first_pic))
                report["ok"].append(f"已请求类目切换 {source_id} → {leaf_id}")
            else:
                schema_body = _fetch_schema(list(first_pic), leaf_id, appeal)
            _check_category_schema(schema_body, leaf_id, appeal)
            # 切换会轮换表单凭据，提交只使用最终响应。报告中仅保留可用于排查的非凭据字段。
            schema_ctx = extract_schema_context(schema_body)
            report["schema_context"] = {
                k: schema_ctx[k] for k in ("category_id", "shop_id", "version") if k in schema_ctx
            }
            if appeal:
                appeal_props = _appeal_properties(pub, execute_js, schema_body, product, leaf_id)
                report["ok"].append("飞书类目申请表单属性已核对，最终结果以平台审核为准")
            original_spec_name = _spec_name_from_product(product, skus)
            matrix = _web_matrix(schema_body, product, skus) if browser_submit else None
            spec_plan = matrix[0] if matrix else _check_category_specs(
                schema_body, original_spec_name, [str(s["name"]) for s in skus],
                {str(s["name"]) for s in skus if s.get("_spec_path") and Path(s["_spec_path"]).is_file()},
                product=product,
            )
            legacy_spec = spec_plan.cp_id is None and not spec_plan.custom_group
            if spec_plan.custom_group:
                report["ok"].append(f"按飞书原名新建规格组「{spec_plan.name}」，共 {len(skus)} 个 SKU")
            elif spec_plan.measure_group_id is not None:
                report["ok"].append(f"{spec_plan.name}已按单品计量模板填写 {len(spec_plan.values)} 个 SKU")
            elif spec_plan.cp_id is not None:
                custom = sum(value["cpv_id"] == 0 for value in spec_plan.values)
                report["ok"].append(
                    f"规格「{spec_plan.name}」cp_id={spec_plan.cp_id}，"
                    f"标准值 {len(spec_plan.values) - custom} 个，自定义值 {custom} 个"
                )
            elif spec_plan.name != original_spec_name:
                report["ok"].append(f"已留空「{original_spec_name}」，用「{spec_plan.name}」保留原 SKU 及图片关联")
        except ValueError as exc:
            report["block"].append(f"类目核验失败：{exc}")
            dump_report(report, out_dir)
            return report
        except Exception as exc:
            report["block"].append(f"获取类目表单失败（{type(exc).__name__}），请检查发布页")
            dump_report(report, out_dir)
            return report

        # ---- 3a.5) 列表未命中时：发布页 options_load 回退 ----
        if freight_id is None:
            try:
                freight_model = build_freight_options_model(
                    goods_category=goods_cat,
                    title=title,
                    pic_urls=list(first_pic),
                )
                # 运费刷新也要保留申诉状态，防止中途退回普通发布。
                freight_model["goods_category_appeal"] = {"value": appeal}
                if execute_js is not None:
                    freight_body = refetch_schema_via_browser(
                        pub,
                        execute_js,
                        action=FREIGHT_TEMPLATE_OPTIONS_ACTION,
                        context=dict(schema_ctx),
                        model=freight_model,
                    )
                    freight_tag = "浏览器现签"
                else:
                    _maybe_refresh("refetchSchema:freight")
                    freight_body = pub.refetch_schema(
                        action=FREIGHT_TEMPLATE_OPTIONS_ACTION,
                        context=dict(schema_ctx),
                        model=freight_model,
                    )
                    freight_tag = "直连"
                opts, pref = parse_freight_template_options(freight_body)
                matched_id, matched_src = match_freight_id_from_options(
                    expect_freight,
                    opts,
                    preferred_value=pref,
                )
                if matched_id is not None:
                    freight_id = matched_id
                    freight_src = matched_src
                    report["ok"].append(
                        f"运费options({freight_tag}) freight_id={freight_id} "
                        f"via={freight_src} n={len(opts)}"
                    )
                    report["freight_options"] = opts
                else:
                    name_show = expect_freight or "(空)"
                    report["warn"].append(
                        f"运费options({freight_tag}) 未匹配名称「{name_show}」；"
                        f"options={opts!r} pref={pref!r}"
                    )
            except Exception as exc:  # noqa: BLE001
                report["warn"].append(f"运费options拉取失败: {exc}")

        if freight_id is None and browser_submit and expect_freight:
            # 仅网页渠道允许把解析延后到本店控件。空编号不能送给商品创建接口。
            report["warn"].append("运费编号未解析，网页将按本店模板全名唯一匹配")
        elif freight_id is None:
            report["block"].append(
                "无法解析 freight_id（列表/options/本地映射均失败）。"
                f"运费模版={expect_freight!r}。"
                "请核对飞书名称是否与店内模板一致，或配置 freight_id。"
            )
            dump_report(report, out_dir)
            return report

        # ---- 3b) 继续传剩余电脑主图及其它素材 ----
        rest_pc = pc_limit[1:]
        if rest_pc:
            more = _upload_paths(
                pub,
                rest_pc,
                "电脑主图-其余",
                on_each=_make_image_hook("pic"),
            )
            uploaded["pic"].extend(more)
        report["ok"].append(f"电脑主图 {len(uploaded['pic'])}")
        if phone:
            uploaded["main_image_three_to_four"] = _upload_paths(
                pub,
                phone[: int(lim["phone"])],
                "手机主图",
                on_each=_make_image_hook("main_image_three_to_four"),
            )
            report["ok"].append(
                f"手机主图 {len(uploaded['main_image_three_to_four'])}"
            )
        if white:
            uploaded["white_background_pic"] = _upload_paths(
                pub,
                white[: int(lim["white"])],
                "白底图",
                on_each=_make_image_hook("white_background_pic"),
            )
            report["ok"].append("白底图 OK")
        if detail:
            uploaded["description"] = _upload_paths(
                pub,
                detail[: int(lim["detail"])],
                "详情",
                on_each=_make_image_hook("description"),
            )
            report["ok"].append(f"详情 {len(uploaded['description'])}")

        spec_urls: dict[str, str] = {}
        for sku in skus:
            sp = sku.get("_spec_path")
            if sp and Path(sp).is_file():
                spec_urls[str(sku["name"])] = _upload_paths(
                    pub,
                    [Path(sp)],
                    f"规格图-{sku['name']}",
                    on_each=_make_image_hook("pic"),
                )[0]
        uploaded["spec_pics"] = spec_urls
        if spec_urls:
            report["ok"].append(f"规格图已上传 {len(spec_urls)}")
            if not include_sku_pic and legacy_spec:
                report["warn"].append(
                    "默认不写入 sku_pic（避免部分类目 code=10013）；"
                    "需要时传 include_sku_pic=True"
                )

        # 尺码图：仅本地有图且尚无结构化尺码时上传（CDN 可直接复用）
        size_cdn = resolve_size_image_url(product)
        size_paths = resolve_size_image_paths(product, asset)
        if (
            not size_cdn
            and size_paths
            and needs_size_info_ai(product, size_image_paths=size_paths)
        ):
            size_cdn = _upload_paths(
                pub,
                size_paths[:1],
                "尺码图",
                on_each=_make_image_hook("size_info"),
            )[0]
            report["ok"].append("尺码图已上传")
        if size_cdn:
            uploaded["size_info_template_img"] = size_cdn
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"上传失败: {type(exc).__name__}: {exc}")
        report["hint"] = "刷新 msToken/a_bogus 后重试；确认 Cookie 仍有效"
        dump_report(report, out_dir)
        return report
    report["uploaded_counts"] = {
        k: (len(v) if isinstance(v, list) else v) for k, v in uploaded.items()
    }

    # 图片上传已同步返回素材地址，直接进入后续预取与表单校验，无需按固定时间等待。
    simulate_manual_prefetch(pub, cfg=risk_cfg, report=report)

    assert schema_body is not None and schema_ctx is not None

    # 统一校验飞书属性与调用方预填的 ID 映射，任何冲突都应在提交前暴露。
    if appeal:
        category_properties, property_errors = appeal_props, []
    else:
        category_properties, property_errors = _resolve_publish_properties(
            schema_body, product, asset_dir=asset
        )
    if property_errors:
        report["block"].extend(property_errors)
        dump_report(report, out_dir)
        return report
    if category_properties:
        report["ok"].append(f"类目属性已按当前 schema 核对 {len(category_properties)} 项")
    # ---- 4.5) 补平台预填属性（对齐影刀“整表单提交”）----
    # 飞书只给业务属性；平台在 getSchema 里还会下发预填的重点属性
    # （手口专用/棉柔亲肤/无护翼 等）。影刀是照抄表单当前值提交的，
    # 我们若只发飞书映射出来的子集，审核侧会按“重点属性缺失”判数据异常。
    # 冲突时以飞书/调用方显式值为准，预填只补空白位。
    prefilled = schema_prefilled_properties(schema_body)
    # 业务要求省略的选填项既不采纳平台预填，也不记作漏填。
    omitted = _omitted_property_ids(schema_body, _affirmed_cosmetics(product))
    definitions = [item for item in list_category_property_defs(schema_body) if item["id"] not in omitted]
    schema_pids = {item["id"] for item in definitions}
    adopted: dict[str, Any] = {}
    for pid, rows in prefilled.items():
        if pid in category_properties or pid not in schema_pids:
            # 已有显式值优先；schema 里已无该属性定义（类目改版残留）别硬塞。
            continue
        category_properties[pid] = rows
        adopted[pid] = rows
    if adopted:
        report["ok"].append(
            f"已补平台预填属性 {len(adopted)} 项: " + "、".join(sorted(adopted))
        )
    _check_property_coverage(definitions, category_properties, report=report)

    # ---- 5) model ----
    if not skus:
        report["block"].append("规格/SKU 为空，无法拼 model")
        dump_report(report, out_dir)
        return report

    # 披肩成功包只在 spec_values.img_url 写图。仅旧版表单允许按开关额外写 sku_pic。
    sku_images = uploaded.get("spec_pics", {}) or {}
    try:
        spec_detail, value_ids = matrix[1:3] if matrix else _build_publish_specs(spec_plan, skus, sku_images)
        sku_rows = _build_publish_sku_rows(
            skus, value_ids, sku_images if include_sku_pic and legacy_spec else {}
        )
    except ValueError as exc:
        report["block"].append(f"销售规格校验失败：{exc}")
        dump_report(report, out_dir)
        return report
    if sku_images:
        report["ok"].append(f"已按规格绑定 {len(sku_images)} 张规格图（spec_values.img_url）")

    market_price = max(float(s["price"]) for s in skus)
    # 只读取最终类目，避免把切换前的售后选项带到新类目。
    final_fields = schema_body["data"]["model"]
    try:
        after_sale = _publish_after_sale(final_fields.get("after_sale") or {})
    except ValueError as exc:
        report["block"].append(str(exc))
        dump_report(report, out_dir)
        return report
    model_extra: dict[str, Any] = {
        "after_sale": after_sale,
        "presell_type": "0",
        "title_prefix": "",
        "title_suffix": "",
        "title_use_brand_name": False,
        "alli_promotion_plan_switch": False,
        "reference_price_enable": False,
        "area_stock_switcher": False,
        "goods_category_appeal": appeal,
    }
    # 飞书已给结构化尺码：直接写入 model，不再调 AI
    if size_info_already_filled(product):
        # 与 size_info_already_filled 接受的两种飞书字段拼写保持一致。
        existing_id = product.get("size_info_template_id") or product.get("尺码模板ID") or product.get("尺码模版ID")
        if existing_id:
            model_extra["size_info_template_id"] = str(existing_id)
        if isinstance(product.get("size_info"), dict):
            model_extra["size_info"] = product["size_info"]

    # getSchema 下发的 model 默认值：发布页 JS 就是拿这些值初始化表单的，
    # 免息活动等字段沿用页面初始值，扣库存方式单独按可选项判断。
    schema_defaults = schema_default_values(schema_body)

    def _schema_default(field: str, fallback: Any) -> Any:
        """取 getSchema 默认值，空值/占位符不算数。"""
        value = schema_defaults.get(field)
        if value in (None, "", [], {}, 0, "0"):
            return fallback
        return value

    # 免息活动模板：getSchema 里常带 ``{activity_template_id: "IFA..."}``；
    # 影刀原样回传，我们也只在拿到真实模板 ID 时提交（否则宁缺勿错）。
    interest_free_id = ""
    raw_ifa = _schema_default("interest_free_activity_id", {})
    if isinstance(raw_ifa, dict):
        interest_free_id = str(raw_ifa.get("activity_template_id") or "").strip()
    elif isinstance(raw_ifa, str):
        interest_free_id = raw_ifa.strip()

    model = build_publish_model(
        goods_category=goods_cat,
        title=title,
        pic_urls=uploaded["pic"],
        price=skus[0]["price"],
        stock=int(skus[0].get("stock") or 0),
        freight_id=freight_id if freight_id is not None else "",
        market_price=market_price,
        # 市场价默认不发（对齐影刀）；需要时 payload 里传 send_market_price=true。
        include_market_price=bool(product.get("send_market_price")),
        # 影刀成功包写 short_product_name；飞书常放在「产品简称__」，本类目未必有「产品名称」。
        short_product_name=_attr_text(
            product, "产品短标题", "short_name", "产品简称__", "产品简称"
        )
        or None,
        main_image_three_to_four_urls=uploaded.get("main_image_three_to_four"),
        white_background_pic_urls=uploaded.get("white_background_pic"),
        description_image_urls=uploaded.get("description"),
        category_properties=category_properties or None,
        # 装修 token：影刀包里 description(HTML) 与 detail_prettify_uri **同时**提交；
        # 只发 HTML 时平台按“未装修详情”审核，图片 OCR 与属性冲突更容易被判异常。
        # 拿不到 token 就别编造，交给 model 自检 warn 出来。
        detail_prettify_uri=_resolve_detail_prettify_uri(product, schema_defaults),
        spec_detail=spec_detail,
        sku_detail=sku_rows,
        delivery_delay_day=str(
            product.get("delivery_delay_day")
            or product.get("发货时效")
            or _schema_default("delivery_delay_day", "2")
        ),
        # 影刀包 reduce_type="2"；旧实现默认 "1" 是早期抓包残留。
        reduce_type=_publish_reduce_type(final_fields.get("reduce_type") or {}),
        support_c_preview=bool(_schema_default("support_c_preview", True)),
        interest_free_activity_id=interest_free_id or None,
        wrap_values=True,
        extra=model_extra,
    )
    report["model_keys"] = sorted(model.keys())
    _check_model_vs_yingdao(model, report=report)

    # ---- 5.5) 仅尺码图 → AI 图析回填 size_info* ----
    size_img = uploaded.get("size_info_template_img") or resolve_size_image_url(
        product
    )
    if needs_size_info_ai(product, size_image_url=size_img if isinstance(size_img, str) else None):
        if not size_img:
            report["warn"].append(
                "类目可能需要尺码表，但未找到尺码图"
                "（素材目录「尺码图」/「尺码表」或字段 size_info_template_img）"
            )
        else:
            try:
                # context 需可写 feature；用 schema_ctx 浅拷贝
                size_ctx = dict(schema_ctx)
                if execute_js is not None:
                    size_body = analyze_size_info_from_image_via_browser(
                        pub,
                        execute_js,
                        image_url=str(size_img),
                        context=size_ctx,
                        model=model,
                    )
                    tag = "浏览器现签"
                else:
                    _maybe_refresh("asyncRefetchSchema:size_info")
                    size_body = analyze_size_info_from_image(
                        pub,
                        image_url=str(size_img),
                        context=size_ctx,
                        model=model,
                    )
                    tag = "直连"
                size_fields = ensure_size_fields_or_raise(
                    extract_size_fields_from_refetch(size_body)
                )
                merge_size_fields_into_model(model, size_fields)
                tid = size_fields.get("size_info_template_id", {}).get("value")
                report["ok"].append(
                    f"尺码AI图析({tag}) OK template_id={tid or '-'}"
                )
                report["size_info_ai"] = {
                    "template_id": tid,
                    "fields": list(size_fields.keys()),
                }
            except (ProductApiError, RuntimeError, ValueError) as exc:
                from ._browser_publish import looks_like_publish_risk_text  # 复用平台风险识别，禁止在要求验证时重试。
                if (browser_submit and len(size_paths)==1 and not looks_like_publish_risk_text(str(exc))
                        and not re.search("验证|禁止|风控|权限|登录",str(exc))):
                    # 只允许有唯一原图的网页任务改用页面解析，验证或禁止提示仍须停止。
                    report["warn"].append("接口未返回尺码表，改用本店网页尺码图入口")
                else:
                    report["block"].append(f"尺码AI图析失败: {exc}")
                    report["hint"] = (
                        "确认尺码图可识别；或手填 size_info_template_id / size_info；"
                        "接口需当次 a_bogus（浏览器现签更稳）"
                    )
                    dump_report(report, out_dir)
                    return report

    # 模板列表可能为空。显式模板和素材图析优先，预演不创建资源；正式提交只创建一次。
    if spec_plan.shared_size and not size_img and not size_info_already_filled(product):
        from taskhub_gateway.lease import LeaseLost  # 取消任务时交回调度层，不回写商品异常。

        if not do_submit:
            report["warn"].append("正式提交时将创建护脐带均码推荐表，预演不创建模板")
        else:
            try:
                tid = _create_band_template(pub, execute_js, schema_ctx, out_dir, skus,
                                            uploaded.get("description") or [])
            except LeaseLost:
                raise
            except (ValueError, RuntimeError, ProductApiError) as exc:
                # 浏览器异常可能携带完整请求地址，不能把会话参数写进飞书备注。
                reason = str(exc).split("url=")[0].split("?")[0][:180]
                report["block"].append(f"护脐带尺码模板创建失败: {reason}")
                dump_report(report, out_dir)
                return report
            model["size_info_template_id"] = {"value": tid}
            report["model_keys"] = sorted(model)
            report["ok"].append("已关联当前店铺的护脐带均码推荐表")

    model_path = out_dir / "publish_model_yingdao.json"
    model_path.write_text(
        json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report["model_path"] = str(model_path)
    report["sku_count"] = len(sku_rows)

    if not do_submit:
        report["warn"].append("do_submit=False，已跳过 addWithSchema")
        dump_report(report, out_dir)
        return report

    def _web_form():
        # 两种提交使用同一次核对的类目、规格和素材，路径只在内存中交给当前任务。
        # API 明确拒绝后也要从原始列恢复组合，不能沿用拍平的展示名。
        web_matrix = matrix if browser_submit else _web_matrix(schema_body, product, skus)
        groups = web_matrix[1] if web_matrix else [g for g in spec_detail if not g.get("is_default")]
        # 复用本店模板列表的实际名称。网页只有名称时也能匹配 API 已确认的编号。
        labels = {str(opt.get("label") or "").strip() for opt in report.get("freight_options", [])
                  if str(opt.get("value")) == str(freight_id) and opt.get("label")}
        # 有名称时，配置默认值、预览商品和近似匹配都不能证明当前店铺使用同一模板。
        explicit = {str(product[key]).strip() for key in ("freight_id", "运费模板ID", "运费模版ID")
                    if product.get(key) not in (None, "")}
        if len(explicit)>1 or any(not code.isdecimal() or int(code)<=0 for code in explicit):
            raise ValueError("商品运费模板编号冲突或无效")
        web_freight = next(iter(explicit), str(freight_id or "") if not expect_freight else "")
        if not explicit and expect_freight:
            matches = [str(opt.get("value")) for opt in report.get("freight_options", [])
                       if str(opt.get("label") or "").strip()==expect_freight and str(opt.get("value") or "").isdecimal()
                       and int(opt["value"])>0]
            if len(matches)>1:
                raise ValueError("本店运费模板重名，请配置对应编号")
            if matches:
                web_freight = matches[0]
        composition = {}
        for definition in definitions:
            for item in category_properties.get(definition["id"], []):
                parts = (item.get("measure_info") or {}).get("values") or []
                if len(parts) == 2 and parts[1].get("unit_name") in ("%", "％"):
                    # 结构化材质与含量必须分别传给页面，不能只保留拼接后的显示名称。
                    composition.setdefault(definition["label"], {})[str(parts[0]["value"])] = str(parts[1]["value"])
        web_rows = web_matrix[3] if web_matrix else [
            {**sku, "name": value["name"]} for sku, value in zip(skus, groups[0]["spec_values"], strict=True)]
        for source, row in zip(skus, web_rows, strict=True):
            leaf = (product.get("规格模板_list") or {}).get(source["name"], {})
            barcode = source.get("barcode") or leaf.get("商品条码") or leaf.get("条形码")
            if barcode:
                row["barcode"] = str(barcode)
            if not web_matrix and len(groups)>1:
                # 固定均码或包装组也参与最终回读，防止第二列被平台重置。
                row["axes"] = [row["name"], *(g["spec_values"][0]["name"] for g in groups[1:])]
            row.setdefault("code", "")
            row.setdefault("stock", 0)
        switch_keys = (
                ("参考价", "reference_price_enable"), ("区域库存", "area_stock_switcher"),
                ("联盟推广计划", "alli_promotion_plan_switch"), ("标题带品牌", "title_use_brand_name"),
        )
        return dict(
            controls=_web_controls(product, asset, folders, final_fields.get("after_sale") or {}, after_sale, skus,
                                   schema=final_fields, model=model),
            title=title, short=(model.get("short_product_name") or {}).get("value"),
            category=goods_cat, freight=expect_freight or (next(iter(labels)) if len(labels)==1 else ""),
            freight_id=web_freight, spec=spec_plan.name, composition=composition,
            # 明确隐藏的控件不属于当前类目，schema 缺项则标记为未核实，曾出现后消失必须拦截。
            optional_switches=[label for label, key in switch_keys if key not in final_fields],
            switches={label: model_extra[key] for label, key in switch_keys
                      if not (final_fields.get(key) or {}).get("hidden")
                      and (final_fields.get(key) or {}).get("available") is not False},
            required=[d["label"] for d in definitions if d.get("required") and d.get("label")],
            skus=web_rows,
            size_path=str(size_paths[0]) if size_paths else "",
            # 网页只传当前本机素材，不把路径持久化到任务参数中。
            pc=list(map(str, pc_limit)), phone=list(map(str, phone[:int(lim["phone"])])),
            white=list(map(str, white[:int(lim["white"])])), detail=list(map(str, detail[:int(lim["detail"])])),
            days=model["delivery_delay_day"]["value"], reduce_type=model["reduce_type"]["value"],
            properties={d["label"]: [v["value_name"] for v in category_properties.get(d["id"], [])
                                     if v.get("value_name")] for d in definitions},
            groups=groups, complex_spec=len(groups) != 1 or spec_plan.measure_group_id is not None,
            size_data=(model.get("size_info") or {}).get("value"),
            size_id=(model.get("size_info_template_id") or {}).get("value"),
            size_required=bool(size_img or size_info_already_filled(product) or spec_plan.shared_size),
        )

    def _prepare_web_form():
        # 明确拒绝时必须先保留切换渠道的信号。配置错误留给编排层报告，不能触发 API 重试。
        try:
            return _web_form()
        except ValueError as exc:
            return {"preparation_error": str(exc)}
        except (KeyError, TypeError, AttributeError, OSError) as exc:
            return {"preparation_error": f"网页输入数据或素材不可用（{type(exc).__name__}）"}

    if browser_submit:
        # 仅复用前面的表单准备，不对已降级店铺再次调用商品创建接口。
        report["publish_mode"] = "browser"
        dump_report(report, out_dir)
        report["_web_form"] = _prepare_web_form()
        return report

    # ---- 6) 提交 ----
    # 只观察本次提交的原始业务响应，异常文案可能丢掉已创建的商品 ID。
    from ._browser_publish import _channel_refused
    refused = False

    def _observe_submit(script):
        nonlocal refused
        refused = False
        raw = execute_js(script)
        refused = _channel_refused(raw)
        return raw

    def _submit_once(*, tag_suffix: str = "") -> None:
        """执行一次 addWithSchema，成功写商品 ID，失败写入 block。"""
        from taskhub_gateway.lease import ensure_lease

        ensure_lease()
        if execute_js is not None:
            resp = add_with_schema_via_browser(
                pub,
                _observe_submit,
                model=model,
                context=schema_ctx,
                category_id=str(leaf_id),
            )
            tag = "浏览器现签" + tag_suffix
        else:
            _maybe_refresh("addWithSchema" + tag_suffix)
            resp = pub.add_with_schema(
                model=model,
                context=schema_ctx,
                category_id=str(leaf_id),
            )
            tag = "直连" + tag_suffix
        report["add_resp"] = {
            "code": resp.get("code"),
            "msg": resp.get("msg"),
            "data": resp.get("data"),
        }
        pid = (resp.get("data") or {}).get("product_id")
        if pid:
            attach_product_identity(report, pid)
            report["ok"].append(
                f"addWithSchema({tag}) 商品ID={report['商品ID']} "
                f"商品链接={report['商品链接']}"
            )
        else:
            report["block"].append(f"addWithSchema 无 product_id: {resp}")

    try:
        _submit_once()
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"addWithSchema: {exc}")
        report["hint"] = "提交失败：检查类目必填属性；确认发布页仍打开 / 签未过期"

    # 部分类目接口拒 sku_pic（10013）；去掉后重试一次，避免整单失败。
    if not refused and sku_images and any(
        _looks_like_sku_pic_unsupported(message)
        for message in (report.get("block") or [])
    ):
        stripped = _strip_sku_pics_from_model(model)
        if stripped > 0:
            report["warn"].append(
                f"类目接口不支持 SKU 图（10013），已去掉 {stripped} 条 "
                "sku_pic 后重试提交"
            )
            report["block"] = [
                message
                for message in (report.get("block") or [])
                if not _looks_like_sku_pic_unsupported(message)
            ]
            report.pop("hint", None)
            model_path.write_text(
                json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            try:
                _submit_once(tag_suffix="+无SKU图")
            except Exception as exc:  # noqa: BLE001
                report["block"].append(f"addWithSchema(无SKU图重试): {exc}")
                report["hint"] = (
                    "去掉 SKU 图后仍提交失败：检查类目必填属性 / 签是否过期"
                )

    # 发品通道风控（如 10013 非官方）打标，供外层循环阻塞
    apply_risk_flags(report)

    dump_report(report, out_dir)
    if refused and report.get("risk_blocked") and not report.get("商品ID") and not report.get("add_resp"):
        # 页面需要本机素材和最终类目，仅在内存中传递，不把这些路径发送到网关。
        report["_web_form"] = _prepare_web_form()
    return report
