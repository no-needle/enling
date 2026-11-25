# -*- coding: utf-8 -*-
"""抖店接口上架流水线（复刻影刀 module4「抖店接口上架」）。

职责
----
把飞书/影刀 ``当前商品`` + 素材目录编排成：

1. 解析类目 / 运费
2. ``batchupload`` 传图（自动分批 ≤10）
3. ``getSchema`` → 填类目属性 → 拼 model
4. ``addWithSchema`` 提交

签名策略
--------
- **传图**：可用影刀注入的 ``msToken`` / ``a_bogus``（``client.set_risk_params``）
- **getSchema / addWithSchema**：a_bogus 绑定当次 URL，**不能**复用 check_version
  的签。传入 ``execute_js`` 时走 ``browser_sign``（页内同步 XHR 现签）；
  未传则走 ``ProductPublisher`` 直连（需调用方在步骤前刷新签）。

知识点
------
- 部分类目 addWithSchema 报 ``10013`` 不支持 SKU 图 → 默认不写 ``sku_pic``
- ``previewDetail`` 易 ``10001010A`` → 运费优先显式 ID / 名称映射
"""

from __future__ import annotations

# json：报告 / model 落盘。
import json

# unquote：影刀 URL 里 a_bogus 常被百分号编码。
from urllib.parse import unquote

# Path：素材与报告路径。
from pathlib import Path

# typing：商品 / 回调。
from typing import Any, Callable

from ..client import DEFAULT_SESSION_PATH, DoudianClient
from ..session.import_cookies import import_cookies_any
from .category import resolve_category_by_names
from .sign import (
    ExecuteJs,
    add_with_schema_via_browser,
    get_schema_via_browser,
)
from .feishu.product import (
    DEFAULT_FOLDERS,
    build_skus_from_product,
    category_names_from_product,
    ensure_first,
    fill_category_properties,
    list_images,
    resolve_asset_dir,
    resolve_freight_id_safe,
)
from .product import (
    ProductPublisher,
    build_publish_model,
    build_sku_detail,
    build_spec_detail,
    extract_schema_context,
    goods_category_from_resolve,
    list_category_property_defs,
)

# 可选：提交前刷新签名的回调 ``() -> {"msToken","a_bogus"}``
RefreshSign = Callable[[], dict[str, str]]

# 消费者侧商品详情页（对齐影刀 process52 / 飞书「商品链接」字段）
PRODUCT_DETAIL_URL_TMPL = (
    "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
    "?id={product_id}&origin_type=604"
)


def build_product_link(product_id: str | int) -> str:
    """由 product_id 拼抖音商品详情链接（飞书「商品链接」用）。"""
    return PRODUCT_DETAIL_URL_TMPL.format(product_id=str(product_id))


def attach_product_identity(report: dict[str, Any], product_id: str | int) -> None:
    """写入商品 ID / 链接（中英文字段都写，方便影刀/飞书取值）。"""
    pid = str(product_id)
    link = build_product_link(pid)
    report["product_id"] = pid
    report["product_url"] = link
    report["商品ID"] = pid
    report["商品链接"] = link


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


def _upload_paths(
    pub: ProductPublisher,
    paths: list[Path],
    label: str,
) -> list[str]:
    """batchupload；内部已按 ≤10 分批。"""
    if not paths:
        return []
    body = pub.batch_upload_images([str(p) for p in paths])
    urls = list(body.get("urls") or [])
    if len(urls) != len(paths):
        raise RuntimeError(
            f"{label} 上传数不匹配: want={len(paths)} got={len(urls)}"
        )
    return urls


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
    include_sku_pic: bool = False,
    report_dir: str | Path | None = None,
    limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """完整上架；返回报告 dict（含 ok/warn/block）。

    :param product: 飞书/影刀「当前商品」或精简 PRODUCT 字典
    :param execute_js: 非空则 getSchema/提交走浏览器现签（推荐）
    :param include_sku_pic: True 才把规格图写入 sku_pic（易 10013，默认关）
    :param do_submit: False 只拼 model 不提交
    """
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

    # ---- 1) 类目 ----
    # 兼容影刀飞书字段与精简 PRODUCT.category
    cat_names = category_names_from_product(product)
    if len(cat_names) < 3 and product.get("category"):
        cat_names = [str(x) for x in product["category"]]
    if len(cat_names) < 3:
        report["block"].append(
            f"完整类目无法解析为三级: {product.get('完整类目') or product.get('category')!r}"
        )
        dump_report(report, out_dir)
        return report
    try:
        cat = resolve_category_by_names(
            client, cat_names[0], cat_names[1], cat_names[2]
        )
        goods_cat = goods_category_from_resolve(cat)
        leaf_id = goods_cat.get("category_leaf_id")
        report["ok"].append(f"类目 leaf={leaf_id} path={'/'.join(cat_names)}")
        report["goods_category"] = goods_cat
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"类目解析失败: {exc}")
        dump_report(report, out_dir)
        return report

    # ---- 2) 运费 ----
    def _preview_fb() -> int:
        return int(pub.resolve_freight_id(None))

    freight_id, freight_src = resolve_freight_id_safe(
        product,
        config=config,
        freight_name_map=freight_name_map,
        preview_fallback=_preview_fb,
        report=report,
    )
    # 精简 PRODUCT 也可直接带 freight_id
    if freight_id is None and product.get("freight_id") not in (None, ""):
        try:
            freight_id = int(product["freight_id"])
            freight_src = "product.freight_id"
        except (TypeError, ValueError):
            pass
    if freight_id is None:
        report["block"].append(
            "无法解析 freight_id。请写 freight_id 或运费模版映射；"
            "不要依赖 previewDetail（易风控）。"
        )
        dump_report(report, out_dir)
        return report
    report["ok"].append(f"运费 freight_id={freight_id} via={freight_src}")
    expect_freight = str(product.get("运费模版") or product.get("freight_name_expect") or "").strip()
    if expect_freight:
        report["freight_name_expect"] = expect_freight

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
    detail = list_images(asset / folders["detail"])
    report["assets"] = {
        "pc": [p.name for p in pc],
        "phone": [p.name for p in phone],
        "white": [p.name for p in white],
        "detail_n": len(detail),
    }
    if len(pc) < 3:
        report["block"].append(
            f"电脑主图不足 3 张（{len(pc)}）dir={asset / folders['pc']}"
        )
        dump_report(report, out_dir)
        return report

    # 精简 PRODUCT.skus 或飞书规格模板
    if product.get("skus"):
        skus = list(product["skus"])
        for s in skus:
            if s.get("spec_pic") and not s.get("_spec_path"):
                sp = asset / folders["spec"] / str(s["spec_pic"])
                s["_spec_path"] = str(sp) if sp.is_file() else ""
    else:
        skus = build_skus_from_product(product, asset / folders["spec"])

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

    uploaded: dict[str, Any] = {}
    try:
        _maybe_refresh("upload")
        uploaded["pic"] = _upload_paths(pub, pc[: int(lim["pc"])], "电脑主图")
        report["ok"].append(f"电脑主图 {len(uploaded['pic'])}")
        if phone:
            uploaded["main_image_three_to_four"] = _upload_paths(
                pub, phone[: int(lim["phone"])], "手机主图"
            )
            report["ok"].append(
                f"手机主图 {len(uploaded['main_image_three_to_four'])}"
            )
        if white:
            uploaded["white_background_pic"] = _upload_paths(
                pub, white[: int(lim["white"])], "白底图"
            )
            report["ok"].append("白底图 OK")
        if detail:
            uploaded["description"] = _upload_paths(
                pub, detail[: int(lim["detail"])], "详情"
            )
            report["ok"].append(f"详情 {len(uploaded['description'])}")

        spec_urls: dict[str, str] = {}
        for sku in skus:
            sp = sku.get("_spec_path")
            if sp and Path(sp).is_file():
                spec_urls[str(sku["name"])] = _upload_paths(
                    pub, [Path(sp)], f"规格图-{sku['name']}"
                )[0]
        uploaded["spec_pics"] = spec_urls
        if spec_urls:
            report["ok"].append(f"规格图已上传 {len(spec_urls)}")
            if not include_sku_pic:
                report["warn"].append(
                    "默认不写入 sku_pic（避免部分类目 code=10013）；"
                    "需要时传 include_sku_pic=True"
                )
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"上传失败: {type(exc).__name__}: {exc}")
        report["hint"] = "刷新 msToken/a_bogus 后重试；确认 Cookie 仍有效"
        dump_report(report, out_dir)
        return report
    report["uploaded_counts"] = {
        k: (len(v) if isinstance(v, list) else v) for k, v in uploaded.items()
    }

    # ---- 4) getSchema ----
    title = str(
        product.get("链接长标题")
        or product.get("title")
        or product.get("销售产品")
        or ""
    )
    try:
        if execute_js is not None:
            schema_body = get_schema_via_browser(
                pub,
                execute_js,
                category_leaf_id=leaf_id,
                title=title,
                pic_urls=uploaded.get("pic"),
            )
            report["ok"].append("getSchema(浏览器现签) OK")
        else:
            _maybe_refresh("getSchema")
            schema_body = pub.get_schema(
                category_leaf_id=leaf_id,
                title=title,
                pic_urls=uploaded.get("pic"),
            )
            report["ok"].append("getSchema(直连) OK")
        schema_ctx = extract_schema_context(schema_body)
        report["schema_context"] = {
            k: schema_ctx[k]
            for k in ("token", "n_token", "category_id", "shop_id", "version")
            if k in schema_ctx
        }
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"getSchema: {exc}")
        report["hint"] = (
            "getSchema 需浏览器现签或当次 a_bogus；"
            "请确认发布页打开且传入 execute_js，或刷新签后直连"
        )
        dump_report(report, out_dir)
        return report

    # 类目属性：飞书「上架属性」或 PRODUCT.category_properties（已是 ID 映射）
    category_properties = product.get("category_properties")
    if not category_properties:
        prop_defs = list_category_property_defs(schema_body)
        category_properties, prop_warn = fill_category_properties(
            prop_defs, product.get("上架属性") or {}
        )
        report["warn"].extend(prop_warn)
    if category_properties:
        report["ok"].append(f"类目属性已填 {len(category_properties)} 项")

    # ---- 5) model ----
    if not skus:
        report["block"].append("规格/SKU 为空，无法拼 model")
        dump_report(report, out_dir)
        return report

    spec_detail, value_ids = build_spec_detail(
        spec_name=_spec_name_from_product(product, skus),
        values=[str(s["name"]) for s in skus],
    )
    sku_rows: list[dict] = []
    for sku, vid in zip(skus, value_ids):
        extra: dict[str, Any] = {}
        if sku.get("code"):
            extra["code"] = sku["code"]
        if include_sku_pic and sku["name"] in uploaded.get("spec_pics", {}):
            extra["sku_pic"] = [uploaded["spec_pics"][sku["name"]]]
        sku_rows.extend(
            build_sku_detail(
                price=sku["price"],
                stock=int(sku.get("stock") or 0),
                spec_detail_ids=[vid],
                for_create=True,
                extra=extra or None,
            )
        )

    market_price = max(float(s["price"]) for s in skus)
    model = build_publish_model(
        goods_category=goods_cat,
        title=title,
        pic_urls=uploaded["pic"],
        price=skus[0]["price"],
        stock=int(skus[0].get("stock") or 0),
        freight_id=freight_id,
        market_price=market_price,
        short_product_name=product.get("产品短标题")
        or product.get("short_name")
        or None,
        main_image_three_to_four_urls=uploaded.get("main_image_three_to_four"),
        white_background_pic_urls=uploaded.get("white_background_pic"),
        description_image_urls=uploaded.get("description"),
        category_properties=category_properties or None,
        spec_detail=spec_detail,
        sku_detail=sku_rows,
        delivery_delay_day=str(
            product.get("delivery_delay_day")
            or product.get("发货时效")
            or "1"
        ),
        wrap_values=True,
        extra={
            "after_sale": {
                "quality_problem_return": {
                    "option_id": None,
                    "selected": True,
                },
                "supply_day_return_selector": {
                    "option_id": "7-1",
                    "selected": True,
                },
            },
            "presell_type": "0",
            "title_prefix": "",
            "title_suffix": "",
            "title_use_brand_name": False,
            "alli_promotion_plan_switch": False,
            "reference_price_enable": False,
            "area_stock_switcher": False,
            "goods_category_appeal": False,
        },
    )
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

    # ---- 6) 提交 ----
    try:
        if execute_js is not None:
            resp = add_with_schema_via_browser(
                pub,
                execute_js,
                model=model,
                context=schema_ctx,
                category_id=str(leaf_id),
            )
            tag = "浏览器现签"
        else:
            _maybe_refresh("addWithSchema")
            resp = pub.add_with_schema(
                model=model,
                context=schema_ctx,
                category_id=str(leaf_id),
            )
            tag = "直连"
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
    except Exception as exc:  # noqa: BLE001
        report["block"].append(f"addWithSchema: {exc}")
        report["hint"] = "提交失败：检查类目必填属性；确认发布页仍打开 / 签未过期"

    dump_report(report, out_dir)
    return report
