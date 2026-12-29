# -*- coding: utf-8 -*-
"""在已打开的抖店发布页内发「由 bdms 现签」的 JSON POST。

职责
----
``getSchema`` / ``addWithSchema`` 的 ``a_bogus`` 绑定当次 URL，不能复用
``check_version`` 等其它接口采到的签。影刀实战结论：在发布页用**同步 XHR**
发请求，让页面 ``secureProxy`` / ``bdms`` 挂钩注入签名。

用法
----
向本模块传入 ``execute_js(script: str) -> Any``：
- 影刀：``browser.execute_javascript(script, execution_world="MAIN")``
- Playwright/CDP：``page.evaluate(script)``（需自行包一层）

知识点
------
- 影刀对 ``async fetch`` 常等不到 Promise → 得到 status=None；故用同步 XHR
- query 里先带 ``__token`` / ``_bid`` 等，**不要**预填 ``a_bogus`` / ``msToken``
"""

from __future__ import annotations

# json：把 path/payload/params 嵌进页面脚本。
import json

# typing：execute_js 回调与返回体。
from typing import Any, Callable

from ..client import DoudianClient
from .product import (
    ProductPublisher,
    build_pic_value,
    wrap_schema_field,
)

# 页面里执行 JS 的回调：入参为完整 ``() => {...}`` 脚本字符串。
ExecuteJs = Callable[[str], Any]


def build_sync_xhr_script(
    path: str,
    payload: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> str:
    """生成同步 XHR 脚本（返回 {status,text,url,len}）。"""
    q = {
        str(k): str(v)
        for k, v in (params or {}).items()
        if v is not None and str(k) not in ("a_bogus", "msToken")
    }
    arg = {"path": path, "payload": payload, "params": q}
    arg_json = json.dumps(arg, ensure_ascii=False)
    return f"""
() => {{
  const arg = {arg_json};
  const path = arg.path;
  const payload = arg.payload;
  const params = arg.params || {{}};
  const qs = Object.keys(params)
    .map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(String(params[k])))
    .join("&");
  let url = path.startsWith("http") ? path : (window.location.origin + path);
  if (qs) url += (url.indexOf("?") >= 0 ? "&" : "?") + qs;
  try {{
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, false);
    xhr.setRequestHeader("Accept", "application/json, text/plain, */*");
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.withCredentials = true;
    xhr.send(JSON.stringify(payload));
    return {{
      status: xhr.status,
      text: xhr.responseText || "",
      url: url,
      finalUrl: xhr.responseURL || url,
      len: (xhr.responseText || "").length,
    }};
  }} catch (e) {{
    return {{
      status: 0,
      text: "",
      error: String(e && e.message ? e.message : e),
      url: url,
      len: 0,
    }};
  }}
}}
"""


def _parse_signed_raw(raw: Any, *, path: str) -> dict[str, Any]:
    """解析 execute_js 返回值；业务失败抛 RuntimeError（文案可触发人工等验证码）。"""
    if raw is None:
        raise RuntimeError("execute_js 返回 None（脚本未执行或页面未就绪）")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"execute_js 返回非 JSON: {raw[:200]}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError(f"execute_js 返回异常: {type(raw)} {raw!r}")
    if raw.get("error"):
        raise RuntimeError(f"页面 XHR 异常: {raw.get('error')}")
    text = raw.get("text") or ""
    if not text:
        raise RuntimeError(
            f"页面 XHR 空包 status={raw.get('status')} url={raw.get('url')}"
        )
    try:
        body = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"页面响应非 JSON: {text[:200]}") from exc
    if not isinstance(body, dict):
        raise RuntimeError(f"页面响应不是对象: {type(body)}")
    code = body.get("code", body.get("st"))
    if code is not None and str(code) not in {"0", "0.0"}:
        raise RuntimeError(
            f"{path} 失败: code={code} msg={body.get('msg')} "
            f"(via browser status={raw.get('status')})"
        )
    return body


def signed_json_post(
    execute_js: ExecuteJs,
    path: str,
    payload: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行同步 XHR 脚本，解析业务 JSON；code!=0 抛 RuntimeError。

    若失败文案像验证码：阻塞等人处理后再自动重试一次。
    """
    from .human_gate import looks_like_captcha_text, maybe_wait_on_error_text

    script = build_sync_xhr_script(path, payload, params)
    try:
        return _parse_signed_raw(execute_js(script), path=path)
    except RuntimeError as exc:
        if not looks_like_captcha_text(str(exc)):
            raise
        maybe_wait_on_error_text(str(exc), stage=f"signed_json_post:{path}")
        return _parse_signed_raw(execute_js(script), path=path)


def query_params_without_sign(client: DoudianClient) -> dict[str, str]:
    """公共 query，去掉 a_bogus/msToken，交给页面 SDK 注入。"""
    params = dict(client.build_common_params())
    params.pop("a_bogus", None)
    params.pop("msToken", None)
    return {str(k): str(v) for k, v in params.items() if v is not None}


def get_schema_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    category_leaf_id: Any,
    title: str,
    pic_urls: list[str] | None,
    category_appeal: bool = False,
) -> dict[str, Any]:
    """浏览器现签版 getSchema（对齐 ProductPublisher.get_schema 请求体）。"""
    pid = pub.ensure_publish_id()
    feature: dict[str, Any] = {
        "session_publish_id": pid,
        "is_publish_by_pic": "false",
    }
    # 与网页点击申请后的图片发布上下文一致，普通商品无需申诉。
    if category_appeal:
        feature.update(is_publish_by_pic="true", publish_by_pic="true",
                       is_in_category_page="true", pub_by_pic_entry_scene="2")
    if pic_urls:
        feature["image_smart_publish_info"] = json.dumps(
            list(pic_urls), ensure_ascii=False, separators=(",", ":")
        )
    payload: dict[str, Any] = {
        "context": {
            "feature": feature,
            "operation_type": "select_normal,normal",
            "ability": [],
            "category_id": str(category_leaf_id),
        },
        "model": {
            "title": wrap_schema_field(title),
            "pic": wrap_schema_field(build_pic_value(list(pic_urls or []))),
            "goods_category_appeal": wrap_schema_field(category_appeal),
        },
    }
    payload.update(pub._common_body_fields())
    params = query_params_without_sign(pub.client)
    return signed_json_post(
        execute_js, "/product/tproduct/getSchema", payload, params
    )


def add_with_schema_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    model: dict[str, Any],
    context: dict[str, Any],
    category_id: str | int,
    check_status: int = 2,
) -> dict[str, Any]:
    """浏览器现签版 addWithSchema。"""
    payload = pub._build_schema_submit_payload(
        model=model,
        context=context,
        category_id=category_id,
        check_status=check_status,
    )
    params = query_params_without_sign(pub.client)
    params["check_status"] = str(check_status)
    return signed_json_post(
        execute_js, "/product/tproduct/addWithSchema", payload, params
    )


def get_freight_template_list_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
) -> dict[str, Any]:
    """浏览器现签版运费模板列表（GET，空 body）。

    抓包为 GET；同步 XHR 仍走页面 SDK 注入 a_bogus。
    """
    # 复用 POST 脚本骨架：method 改为 GET、不发 JSON body
    import json as _json

    params = query_params_without_sign(pub.client)
    params["_a"] = "1"
    path = "/freight/template/getFreightTemplateList"
    q = {str(k): str(v) for k, v in params.items() if v is not None}
    arg_json = _json.dumps({"path": path, "params": q}, ensure_ascii=False)
    script = f"""
() => {{
  const arg = {arg_json};
  const path = arg.path;
  const params = arg.params || {{}};
  const qs = Object.keys(params)
    .map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(String(params[k])))
    .join("&");
  let url = path.startsWith("http") ? path : (window.location.origin + path);
  if (qs) url += (url.indexOf("?") >= 0 ? "&" : "?") + qs;
  try {{
    const xhr = new XMLHttpRequest();
    xhr.open("GET", url, false);
    xhr.setRequestHeader("Accept", "application/json, text/plain, */*");
    xhr.withCredentials = true;
    xhr.send(null);
    return {{
      status: xhr.status,
      text: xhr.responseText || "",
      url: url,
      finalUrl: xhr.responseURL || url,
      len: (xhr.responseText || "").length,
    }};
  }} catch (e) {{
    return {{
      status: 0,
      text: "",
      error: String(e && e.message ? e.message : e),
      url: url,
      len: 0,
    }};
  }}
}}
"""
    return _parse_signed_raw(execute_js(script), path=path)


def refetch_schema_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    action: str,
    context: dict[str, Any],
    model: dict[str, Any],
    trigger: Any = None,
    trigger_type: str = "",
) -> dict[str, Any]:
    """浏览器现签版 refetchSchema（运费下拉 ``freight_template_options_load`` 等）。"""
    payload: dict[str, Any] = {
        "trigger": [] if trigger is None else trigger,
        "trigger_type": trigger_type,
        "context": context,
        "model": model,
    }
    payload.update(pub._common_body_fields())
    params = query_params_without_sign(pub.client)
    params["action"] = str(action)
    return signed_json_post(
        execute_js, "/product/tproduct/refetchSchema", payload, params
    )


def async_refetch_schema_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    action: str,
    context: dict[str, Any],
    model: dict[str, Any],
    trigger: Any = None,
    trigger_type: str = "manual",
) -> dict[str, Any]:
    """浏览器现签版 asyncRefetchSchema（尺码图 AI 等）。"""
    payload: dict[str, Any] = {
        "trigger": [] if trigger is None else trigger,
        "trigger_type": trigger_type,
        "context": context,
        "model": model,
    }
    payload.update(pub._common_body_fields())
    params = query_params_without_sign(pub.client)
    params["action"] = str(action)
    return signed_json_post(
        execute_js, "/product/tproduct/asyncRefetchSchema", payload, params
    )


def get_async_refetch_schema_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    action: str,
    task_id: str,
    context: dict[str, Any] | None = None,
    model: dict[str, Any] | None = None,
    trigger: Any = None,
    trigger_type: str = "manual",
) -> dict[str, Any]:
    """浏览器现签版 getAsyncRefetchSchema 轮询。"""
    payload: dict[str, Any] = {
        "trigger": [] if trigger is None else trigger,
        "trigger_type": trigger_type,
        "context": context if context is not None else {},
        "model": model if model is not None else {},
    }
    payload.update(pub._common_body_fields())
    params = query_params_without_sign(pub.client)
    params["action"] = str(action)
    params["task_id"] = str(task_id)
    return signed_json_post(
        execute_js, "/product/tproduct/getAsyncRefetchSchema", payload, params
    )


def analyze_size_info_from_image_via_browser(
    pub: ProductPublisher,
    execute_js: ExecuteJs,
    *,
    image_url: str,
    context: dict[str, Any],
    model: dict[str, Any],
    poll: bool = True,
    default_interval_ms: int = 2000,
    default_timeout_ms: int = 40000,
) -> dict[str, Any]:
    """页内现签：尺码图 AI（asyncRefetch + 轮询）。

    与直连 ``size_ai.analyze_size_info_from_image`` 同语义；轮询每次重新现签，
    因 ``a_bogus`` 绑定当次 URL。
    """
    # time：轮询间隔。
    import time

    from .size_ai import (
        SIZE_AI_ACTION,
        parse_async_options_url,
    )

    url = str(image_url or "").strip()
    if not url:
        raise ValueError("image_url 不能为空")
    ctx = dict(context)
    feature = dict(ctx.get("feature") or {})
    feature["size_info_template_img"] = url
    feature.setdefault("not_first_render", "1")
    ctx["feature"] = feature

    start = async_refetch_schema_via_browser(
        pub,
        execute_js,
        action=SIZE_AI_ACTION,
        context=ctx,
        model=model,
    )
    if not poll:
        return start

    data = start.get("data") if isinstance(start.get("data"), dict) else {}
    opts = data.get("async_options") if isinstance(data.get("async_options"), dict) else {}
    opt_url = str(opts.get("url") or "").strip()
    if not opt_url:
        return start
    parsed = parse_async_options_url(opt_url)
    action = str(parsed.get("action") or SIZE_AI_ACTION).strip()
    task_id = str(parsed.get("task_id") or "").strip()
    if not task_id:
        raise RuntimeError(f"async_options.url 无 task_id: {opt_url}")

    started = time.time()
    try:
        interval_ms = int(opts.get("interval") or default_interval_ms)
    except (TypeError, ValueError):
        interval_ms = default_interval_ms
    try:
        timeout_ms = int(opts.get("timeout") or default_timeout_ms)
    except (TypeError, ValueError):
        timeout_ms = default_timeout_ms
    deadline = started + max(1.0, timeout_ms / 1000.0)

    body = start
    while True:
        if time.time() >= deadline:
            raise RuntimeError(
                f"getAsyncRefetchSchema(浏览器) 轮询超时 task_id={task_id}"
            )
        time.sleep(max(0.05, interval_ms / 1000.0))
        body = get_async_refetch_schema_via_browser(
            pub,
            execute_js,
            action=action,
            task_id=task_id,
            context=ctx,
            model=model,
        )
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        status = str(data.get("status") or "").strip().lower()
        if status in {"success", "succeeded", "done"}:
            return body
        if status in {"failed", "fail", "error", "terminated"}:
            raise RuntimeError(
                f"getAsyncRefetchSchema(浏览器) 失败 status={status}"
            )
        more = data.get("async_options") if isinstance(data.get("async_options"), dict) else {}
        if more.get("url"):
            parsed2 = parse_async_options_url(str(more.get("url")))
            action = str(parsed2.get("action") or action).strip()
            task_id = str(parsed2.get("task_id") or task_id).strip()
            try:
                interval_ms = int(more.get("interval") or interval_ms)
            except (TypeError, ValueError):
                pass
            continue
        mdl = data.get("model") if isinstance(data.get("model"), dict) else {}
        if any(
            k in mdl
            for k in ("size_info_template_id", "size_info", "size_chart_form")
        ):
            return body
