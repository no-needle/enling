# -*- coding: utf-8 -*-
"""天猫发布图片上传：优先 stream-upload，回退 ``/tmall/uploadImage``。

设计取舍
--------
- ``/tmall/uploadImage`` 本地上传硬限制约 **500KB**（字段名必须 ``itemImage``）。
- 飞书主图常更大 → 默认走 ``stream-upload.taobao.com``（字段 ``file``），
  与探活 / 影刀大图通道一致。
- 返回统一 ``{url, name, size, pix, source}``，可直接写入 ``images`` /
  ``mainImagesGroup.images``。

相关知识点
----------
- multipart：requests 的 ``files=``；Cookie 由 Session 自动带
- CDN url 常以 ``//`` 开头，写入表单前补 ``https:``
"""

from __future__ import annotations

# Path：本地图片路径。
from pathlib import Path

# typing：返回结构。
from typing import Any

from ..client import TmallClient
from .category_page import PublishError

__all__ = [
    "STREAM_UPLOAD_URL",
    "normalize_cdn_url",
    "upload_image_stream",
    "upload_image_local",
    "upload_main_image",
]

STREAM_UPLOAD_URL = (
    "https://stream-upload.taobao.com/api/upload.api"
    "?_input_charset=utf-8&appkey=tu&autoCompress=false&compress=false"
    "&folderId=0&picCompress=true&watermark=false"
)


def normalize_cdn_url(url: str) -> str:
    text = str(url or "").strip()
    if text.startswith("//"):
        return "https:" + text
    return text


def _guess_pix(path: Path) -> str:
    """可选：用 opencv/numpy 读尺寸；失败则空串（站点不强制 pix）。"""
    try:
        import cv2  # noqa: WPS433 — 项目已有 opencv-headless
        import numpy as np  # noqa: WPS433

        data = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            return ""
        h, w = img.shape[:2]
        return f"{w}x{h}"
    except Exception:  # noqa: BLE001
        return ""


def upload_image_stream(
    client: TmallClient,
    file_path: str | Path,
    *,
    referer: str | None = None,
) -> dict[str, Any]:
    """大图通道：POST stream-upload；成功取 ``object.url``。"""
    path = Path(file_path)
    if not path.is_file():
        raise PublishError(f"上传文件不存在：{path}")
    raw = path.read_bytes()
    headers = {
        "Referer": referer
        or f"https://{client.domain}/tmall/publish.htm",
        "Accept": "application/json, text/plain, */*",
    }
    # 不用 client.post 的 json/data，改走 session 以带 Cookie + multipart。
    resp = client.session.post(
        STREAM_UPLOAD_URL,
        files={"file": (path.name, raw, _mime_for(path))},
        headers={**client._default_headers(), **headers},  # noqa: SLF001
        timeout=client.timeout,
    )
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(
            f"stream-upload 非 JSON（HTTP {resp.status_code}）：{exc}"
        ) from None
    if not isinstance(body, dict) or not body.get("success"):
        raise PublishError(f"stream-upload 失败：{str(body)[:300]}")
    obj = body.get("object") or {}
    url = normalize_cdn_url(str(obj.get("url") or ""))
    if not url:
        raise PublishError(f"stream-upload 无 url：{str(body)[:240]}")
    pix = str(obj.get("pix") or "") or _guess_pix(path)
    return {
        "url": url,
        "name": path.name,
        "size": int(obj.get("size") or len(raw)),
        "pix": pix,
        "fileId": obj.get("fileId"),
        "source": "stream-upload",
        "raw": body,
    }


def upload_image_local(
    client: TmallClient,
    file_path: str | Path,
    *,
    max_bytes: int = 480_000,
    referer: str | None = None,
) -> dict[str, Any]:
    """小图通道：``/tmall/uploadImage``，字段 ``itemImage``；超限直接报错。"""
    path = Path(file_path)
    if not path.is_file():
        raise PublishError(f"上传文件不存在：{path}")
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        raise PublishError(
            f"本地 uploadImage 限制约 {max_bytes} 字节，当前 {len(raw)}；"
            "请改用 stream-upload"
        )
    token = client.session.cookies.get("_tb_token_") or ""
    url = "/tmall/uploadImage"
    if token:
        url = f"{url}?_tb_token_={token}"
    headers = {
        "Referer": referer
        or f"https://{client.domain}/tmall/publish.htm",
        "x-requested-with": "XMLHttpRequest",
        "Accept": "application/json, text/plain, */*",
    }
    files = {"itemImage": (path.name, raw, _mime_for(path))}
    data = {"_tb_token_": token} if token else None
    resp = client.session.post(
        client._abs_url(url),  # noqa: SLF001
        files=files,
        data=data,
        headers={**client._default_headers(), **headers},  # noqa: SLF001
        timeout=client.timeout,
    )
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(
            f"uploadImage 非 JSON（HTTP {resp.status_code}）：{exc}"
        ) from None
    if not isinstance(body, dict) or str(body.get("code")) not in ("0", "0.0"):
        raise PublishError(f"uploadImage 失败：{str(body)[:300]}")
    img = normalize_cdn_url(str(body.get("imgURL") or ""))
    if not img:
        raise PublishError(f"uploadImage 无 imgURL：{str(body)[:240]}")
    return {
        "url": img,
        "name": str(body.get("fileName") or path.name),
        "size": int(body.get("size") or len(raw)),
        "pix": _guess_pix(path),
        "source": "uploadImage",
        "raw": body,
    }


def upload_main_image(
    client: TmallClient,
    file_path: str | Path,
    *,
    referer: str | None = None,
) -> dict[str, Any]:
    """主图：先 stream-upload，失败再尝试本地 uploadImage。"""
    try:
        return upload_image_stream(client, file_path, referer=referer)
    except PublishError as stream_err:
        try:
            return upload_image_local(client, file_path, referer=referer)
        except PublishError as local_err:
            raise PublishError(
                f"主图上传失败。stream-upload: {stream_err}；"
                f"uploadImage: {local_err}"
            ) from local_err


def make_square_image(
    file_path: str | Path,
    *,
    side: int = 800,
    out_dir: str | Path | None = None,
) -> Path:
    """把本地图缩放到 ``side x side``（透明素材图硬性 800*800）。

    用 opencv-headless；居中裁正方形再缩放，避免拉伸变形太狠。
    """
    src = Path(file_path)
    if not src.is_file():
        raise PublishError(f"本地图不存在：{src}")
    try:
        import cv2  # noqa: WPS433
        import numpy as np  # noqa: WPS433
    except ImportError as exc:
        raise PublishError("缺少 opencv/numpy，无法生成 800x800 透明素材图") from exc

    data = np.fromfile(str(src), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise PublishError(f"无法解码图片：{src}")
    h, w = img.shape[:2]
    side_src = min(h, w)
    y0 = (h - side_src) // 2
    x0 = (w - side_src) // 2
    crop = img[y0 : y0 + side_src, x0 : x0 + side_src]
    resized = cv2.resize(crop, (side, side), interpolation=cv2.INTER_AREA)
    dest_dir = Path(out_dir) if out_dir else src.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{src.stem}_{side}x{side}.jpg"
    ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok:
        raise PublishError("编码 800x800 JPEG 失败")
    dest.write_bytes(buf.tobytes())
    return dest


def upload_white_bg_image(
    client: TmallClient,
    file_path: str | Path,
    *,
    referer: str | None = None,
    side: int = 800,
) -> dict[str, Any]:
    """透明素材图：先做成 side×side 再 stream-upload。"""
    square = make_square_image(file_path, side=side)
    got = upload_main_image(client, square, referer=referer)
    got["pix"] = f"{side}x{side}"
    got["local_square"] = str(square)
    return got


def _mime_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".gif":
        return "image/gif"
    return "application/octet-stream"
