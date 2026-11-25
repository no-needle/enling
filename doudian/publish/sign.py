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
) -> dict[str, Any]:
    """浏览器现签版 getSchema（对齐 ProductPublisher.get_schema 请求体）。"""
    pid = pub.ensure_publish_id()
    feature: dict[str, Any] = {
        "session_publish_id": pid,
        "is_publish_by_pic": "false",
    }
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
            "goods_category_appeal": wrap_schema_field(False),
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
