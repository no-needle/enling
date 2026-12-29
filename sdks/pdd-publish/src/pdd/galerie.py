# -*- coding: utf-8 -*-
"""拼多多图片素材上传（galerie 三段式直传）。

链路
----
拼多多的图片存储是「主站发签名 → 文件域查入口 → 文件域收图」的三段式，
素材（``mms-goods-image`` 桶）与商品主图共用它::

    step1  POST https://mms.pinduoduo.com/galerie/business/get_signature
           入参  {"bucket_tag": "mms-goods-image"}
           出参  {"success": true, "error_code": 1000000,
                  "result": {"signature": "<664 字符 base64url>"}}
           要求  anti-content + x-visit-time + referer（三者配对，见 anti_content）

    step2  POST https://file.pinduoduo.com/api/galerie/get_endpoint
           入参  同上
           出参  {"endpoint": "file.pinduoduo.com",
                  "endpoints": ["file.pinduoduo.com", "file-b.pinduoduo.com"]}
           注意  这个响应**没有** success/error_code 包装，也没有 result 层

    step3  POST https://file.pinduoduo.com/v3/store_image
           入参  multipart/form-data
                 upload_sign      step1 拿到的 signature，原样回传
                 image            图片二进制 + 文件名 + Content-Type
                 pic_operations   图片后处理规则（七牛 DSL）
           出参  图片可访问 URL（见 ``_extract_url`` 的兼容字段表）

为什么后两步不需要 anti-content
------------------------------
主站负责鉴权（登录态 + 反爬），文件域只认 ``upload_sign`` 这个一次性令牌。
所以抗风险的部分只有 step1，step2/step3 是干净的对象存储接口。

时效
----
``signature`` 有效期很短（实测半小时内即报 ``48005 签名已过期``），所以三步必须
连着跑，不能把签名存下来复用。

标准库 / 第三方依赖
-------------------
- ``mimetypes``：按扩展名推断图片 MIME，multipart 的 Content-Type 要与真实格式
  一致；推不出来时回退 ``application/octet-stream``（服务端会按扩展名再兜一次）。
- ``json``：构造 ``pic_operations``。
- ``pathlib``：图片路径。
"""

from __future__ import annotations

# json：pic_operations 是 JSON 字符串，不能传 dict（requests 会编码成表单字段）。
import json
from contextlib import AbstractContextManager, nullcontext
from typing import Callable

# mimetypes：图片 MIME 推断。
import mimetypes

# random + string：``create_file_id`` 要造一个 7 位随机文件名。
# 平台抓包里传的就是这种串（如 ``Rsr0PGF``），既不像业务名也不做校验，
# 但 ``name`` 字段必填，所以按同样形状随机生成。
import random
import string

# Path：统一处理 str / Path 两种入参。
from pathlib import Path

# typing：响应体结构灵活（不同 bucket 返回字段不完全一致），统一用 Any + 兼容解析。
from typing import Any

from .client import PddApiError, PddClient

__all__ = [
    "DEFAULT_BUCKET_TAG",
    "DEFAULT_FILE_HOST",
    "DEFAULT_PIC_OPERATIONS",
    "GalerieError",
    "PddGalerie",
]

# 商品/素材图片桶。素材中心的其它桶（如详情图）按抓包补常量。
DEFAULT_BUCKET_TAG = "mms-goods-image"

# 各类素材的桶名（2026-12-02 从商品编辑页 JS 的 get_signature 调用点读到）：
#   ``get_signature({bucket_tag: e || "mms-material-img"})``  ← 素材中心/主图组件
#   ``get_signature({bucket_tag: e || "detail"})``            ← 详情图上传
# 视频走单独分支（bucket_tag 由调用方传 ``video``）。
# 换桶只影响签名，上传入口（file 域）与 store_image 流程完全相同。
BUCKET_GOODS_IMAGE = "mms-goods-image"   # 商品主图 / 白底图（默认）
BUCKET_MATERIAL = "mms-material-img"     # 素材中心素材图
BUCKET_DETAIL = "detail"                 # 详情图
BUCKET_VIDEO = "video"                   # 视频

BUCKET_BY_PURPOSE: dict[str, str] = {
    "goods": BUCKET_GOODS_IMAGE,
    "main": BUCKET_GOODS_IMAGE,
    "material": BUCKET_MATERIAL,
    "detail": BUCKET_DETAIL,
    "video": BUCKET_VIDEO,
}

# ⚠️ 两个域名不是一回事（2026-12-02 实测）：
#   - ``pfs.pinduoduo.com/...``           上传入口返回的地址（signature 域）
#   - ``img.pddpic.com/mms-goods-image/...``  图片 CDN（商品里真正引用的地址）
# ``mms-goods-image`` 桶上传回来的是 pfs 地址，而 ``mms-material-img`` 桶直接回
# ``img.pddpic.com`` 的 CDN 地址。凡是「要把图挂到某处」的接口（如素材中心
# ``material/create`` / ``batchCreateMaterial``）只认**已登记在图片空间/CDN 上的地址**，
# 传 pfs 地址会回「图片不存在，请通过拼多多商家后台上传商品素材图片」。
# 文章里说的 `Content` 用 CDN 地址，指的就是 ``img.pddpic.com`` 这一种。



# 文件域默认主机。step2 会返回真实入口，这里只是兜底。
DEFAULT_FILE_HOST = "file.pinduoduo.com"

# 默认图片后处理：统一转 JPEG（质量 80）+ 最长边限制 2000px。
# 这是七牛的处理 DSL，拼多多自建存储兼容这套语法；改数字即可调整画质与尺寸。
DEFAULT_PIC_OPERATIONS: dict[str, Any] = {
    "rules": [
        {"rule": "imageMogr2/format/jpeg/quality/80|imageView2/2/w/2000/h/2000"}
    ]
}

# step3 里 url 可能出现的字段名（不同版本/桶返回不一致，逐个试）。
_URL_KEYS = ("url", "image_url", "imageUrl", "img_url", "resource_url", "uri")


class GalerieError(PddApiError):
    """图片上传链路失败（签名过期 / 非法请求 / 响应里取不到 URL）。"""


class PddGalerie:
    """拼多多图片上传客户端。

    用法::

        from pdd import PddClient
        from pdd.anti_content import parse_devtools
        from pdd.galerie import PddGalerie

        client = PddClient()
        client.load_session()
        client.apply_anti_content(parse_devtools(devtools_text))
        url = PddGalerie(client).upload_image("a.jpg")
    """

    def __init__(
        self,
        client: PddClient,
        *,
        bucket_tag: str = DEFAULT_BUCKET_TAG,
        file_host: str = DEFAULT_FILE_HOST,
        timeout: float = 60,
    ) -> None:
        self.client = client
        self.bucket_tag = bucket_tag
        self.file_host = file_host
        self.timeout = timeout

    # ------------------------------------------------------------------ step1

    def get_signature(self) -> str:
        """申请上传签名（step1）。这是整条链唯一需要 anti-content 的一步。"""
        body = self.client.api_post(
            "/galerie/business/get_signature",
            json_body={"bucket_tag": self.bucket_tag},
        )
        result = body.get("result") if isinstance(body, dict) else None
        signature = (result or {}).get("signature") if isinstance(result, dict) else None
        if not signature:
            raise GalerieError(
                "get_signature 响应里没有 result.signature",
                code=(body or {}).get("error_code") if isinstance(body, dict) else None,
                body=body if isinstance(body, dict) else {},
            )
        return str(signature)

    # ------------------------------------------------------------------ step2

    def get_upload_host(self) -> str:
        """查上传入口（step2），返回第一步端点的主机名。"""
        body = self.client.api_post(
            f"https://{self.file_host}/api/galerie/get_endpoint",
            json_body={"bucket_tag": self.bucket_tag},
            # 文件域只做轻校验：带 cookie 与 ETag 即可，不需要 anti-content
            headers={"origin": "https://mms.pinduoduo.com", "sec-fetch-site": "same-site"},
        )
        host = self._extract_host(body)
        if host:
            self.file_host = host
        return self.file_host

    @staticmethod
    def _extract_host(body: Any) -> str | None:
        """从 step2 响应里取主机名。

        已知结构是顶层 ``{"endpoint": "...", "endpoints": [...]}``，但为兼容
        将来可能的 ``{"result": {...}}`` 包装，两处都查。
        """
        if not isinstance(body, dict):
            return None
        for source in (body, body.get("result") or {}):
            if not isinstance(source, dict):
                continue
            value = source.get("endpoint") or source.get("host")
            if isinstance(value, str) and value:
                return value.strip().rstrip("/")
            endpoints = source.get("endpoints")
            if isinstance(endpoints, list) and endpoints:
                first = endpoints[0]
                if isinstance(first, str) and first:
                    return first.strip().rstrip("/")
        return None

    # ------------------------------------------------------------------ step3

    def store_image(
        self,
        signature: str,
        image: str | Path,
        *,
        pic_operations: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """把图片提交给文件域（step3），返回原始响应体。"""
        path = Path(image)
        if not path.is_file():
            raise FileNotFoundError(path)

        # MIME 要与真实文件一致：PNG 传成 jpeg 时部分桶会拒收或转码出错。
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        body = self.client.api_post(
            f"https://{self.file_host}/v3/store_image",
            # multipart：requests 见 files= 会自己拼 boundary，
            # 但前提是 headers 里没有现成的 content-type，
            # 所以显式把默认的 application/json 删掉（None = 删除）。
            headers={
                "content-type": None,
                "origin": "https://mms.pinduoduo.com",
                "sec-fetch-site": "same-site",
                "sec-fetch-mode": "cors",
                "sec-fetch-dest": "empty",
            },
            data={
                "upload_sign": signature,
                "pic_operations": json.dumps(
                    pic_operations or DEFAULT_PIC_OPERATIONS,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
            files={"image": (path.name, path.read_bytes(), mime)},
            timeout=self.timeout,
        )
        return body if isinstance(body, dict) else {"result": body}

    # ------------------------------------------------------------- 组合入口

    def upload_image(
        self,
        image: str | Path,
        *,
        pic_operations: dict[str, Any] | None = None,
        stage: Callable[[str], AbstractContextManager] = nullcontext,
    ) -> str:
        """一步上传：签名 → 入口 → 收图，返回图片 URL。

        三步必须连着跑：``signature`` 有效期很短（实测半小时内即过期）。
        """
        with stage("get_signature"):
            signature = self.get_signature()
        with stage("get_endpoint"):
            self.get_upload_host()
        with stage("store_image"):
            body = self.store_image(signature, image, pic_operations=pic_operations)
            url = self._extract_url(body)
            if not url:
                raise GalerieError("store_image 响应里找不到图片 URL", body=body)
        return url

    def create_file_id(self, url: str, *, extension: str = "jpeg", name: str = "") -> int | None:
        """把一张已上传的图床 URL 注册成平台「文件记录」，返回 ``file_id``。

        **抓包来源**（2026-12-08，商家后台手动点「发布」）：

            POST https://mms.pinduoduo.com/garner/mms/file/create
            {"url": "https://pfs.pinduoduo.com/L90k...jpeg",
             "extension": "jpeg", "name": "Rsr0PGF"}

        随后 ``goodsCommit/action/edit`` 的 ``gallery[]`` 里，同一张图就带上
        ``"file_id": 92639360649``。而我们之前一直是 ``file_id: null``。

        ``file_id`` 是平台内部的素材记录号，详情图/楼层图带上它，服务端才认
        「这张图是本店素材库里的」，审核链路也更顺。缺它的表现不是直接报错，
        而是图能显示、审核却挑毛病（尺寸提示之类），很难查。

        :param url: ``store_image`` 拿到的 ``pfs.pinduoduo.com/...`` 地址
        :param extension: 文件扩展名，JPEG 图填 ``jpeg``（与文件名无关）
        :param name: 平台侧文件名，抓包里是 7 位随机串；留空自动生成
        :return: 整数 ``file_id``；服务端没回这个字段时返回 ``None``
            （调用方保持 ``null`` 即可，不算失败）
        """
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            raise GalerieError(f"create_file_id 需要 http(s) 地址，收到: {url!r}")

        # 抓包里 name 是 7 位大小写混合串，像随机 ID 而不像业务名；照抄即可，
        # 服务端不校验内容，但字段本身是必填。
        file_name = name.strip() or "".join(
            random.choice(string.ascii_letters) for _ in range(7)
        )
        body = {"url": target, "extension": extension, "name": file_name}
        try:
            data = self.client.api_post("/garner/mms/file/create", json_body=body)
        except Exception as exc:  # noqa: BLE001 — 上层可按需降级
            raise GalerieError(f"garner/mms/file/create 失败: {exc}", body={}) from exc

        # 返回值形状在不同版本里变过，按几个常见位置找：result.file_id / result.id / file_id
        candidates: list[Any] = []
        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(result, dict):
            candidates += [result.get("file_id"), result.get("id"), result.get("fileId")]
        elif isinstance(result, (int, str)):
            candidates.append(result)
        if isinstance(data, dict):
            candidates += [data.get("file_id"), data.get("id")]

        for value in candidates:
            try:
                if value is not None and str(value).strip().isdigit():
                    return int(value)
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _extract_url(body: Any) -> str | None:
        """从 step3 响应里取出图片地址。

        返回结构随桶/版本变化，按 ``_URL_KEYS`` 逐层试探；取不到就交给调用方
        报错（宁可失败，也不要返回一个猜出来的地址）。
        """

        def walk(node: Any, depth: int = 0) -> str | None:
            if depth > 4 or node is None:
                return None
            if isinstance(node, str):
                return node if node.startswith(("http://", "https://", "//")) else None
            if isinstance(node, dict):
                for key in _URL_KEYS:
                    value = node.get(key)
                    if isinstance(value, str) and value:
                        return value
                for value in node.values():
                    found = walk(value, depth + 1)
                    if found:
                        return found
            if isinstance(node, list):
                for item in node:
                    found = walk(item, depth + 1)
                    if found:
                        return found
            return None

        found = walk(body)
        if found and found.startswith("//"):
            # 协议相对地址补全，方便直接塞进商品主图字段
            return "https:" + found
        return found
