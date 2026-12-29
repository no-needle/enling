# -*- coding: utf-8 -*-
"""云码 HTTP 客户端：图像验证码识别（对照官网 customApi + 影刀 ym_captcha_recognition）。

能力
----
- ``recognize``：通用单图（``image`` + ``type``）
- ``recognize_slider_pair``：双图缺口（``slide_image`` + ``background_image``）
- ``recognize_click``：点选（``image`` + ``extra`` 语义）
- ``get_balance``：积分余额
- 入参支持 bytes / Path / 已是 base64 的 str

成功判定
--------
响应 ``code == 10000`` 且 ``msg`` 常为「识别成功」；答案在
``data.data``（数英字符串 / 滑块像素距离 / 点选坐标等）。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# base64：把本地图或 bytes 编成接口要求的字符串。
import base64

# json：少数场景兜底。
import json

# Path：本地文件路径入参。
from pathlib import Path

# typing：载荷与返回。
from typing import Any

# requests：同步 POST JSON；与仓库其它 HTTP 客户端一致。
import requests

from .config import JfbymConfigError, load_jfbym_config, require_token
from . import types as captcha_types

__all__ = [
    "JfbymError",
    "JfbymClient",
    "to_base64",
    "parse_result_data",
]


class JfbymError(Exception):
    """云码请求或识别失败。"""


def to_base64(image: str | bytes | Path) -> str:
    """把图片规范成**纯** base64 字符串（不含 ``data:image/...;base64,`` 前缀）。

    - ``bytes``：直接编码
    - ``Path`` / 存在的本地路径字符串：读文件再编码
    - 其它 ``str``：视为已是 base64（若带 data-URL 前缀则剥掉）
    """
    if isinstance(image, bytes):
        return base64.b64encode(image).decode("ascii")
    if isinstance(image, Path):
        return base64.b64encode(image.read_bytes()).decode("ascii")
    text = str(image or "").strip()
    if not text:
        raise JfbymError("图片内容为空")
    # 本地路径
    path = Path(text)
    if path.is_file():
        return base64.b64encode(path.read_bytes()).decode("ascii")
    # data URL
    if "," in text and text.lower().startswith("data:"):
        text = text.split(",", 1)[1].strip()
    return text


def parse_result_data(response_json: dict[str, Any]) -> str:
    """从云码响应取出 ``data.data`` 字符串；失败抛 ``JfbymError``。"""
    if not isinstance(response_json, dict):
        raise JfbymError(f"云码响应不是 JSON 对象: {type(response_json)!r}")
    code = response_json.get("code")
    msg = str(response_json.get("msg") or "")
    # 10000 = 成功（官网/社区约定）
    if code is not None and int(code) != 10000:
        raise JfbymError(f"云码识别失败 code={code} msg={msg or '-'}")
    data = response_json.get("data")
    if data is None:
        raise JfbymError(f"云码响应无 data 字段 msg={msg or '-'}")
    if isinstance(data, dict):
        # 常见：{"data": "答案", ...}；影刀也读 data["data"]["data"] 两层
        inner = data.get("data")
        if inner is None and "data" not in data:
            # 有的接口直接把答案放在 data 字符串
            raise JfbymError(f"云码 data 结构异常: {data!r}")
        if isinstance(inner, (dict, list)):
            return json.dumps(inner, ensure_ascii=False)
        return str(inner if inner is not None else "")
    return str(data)


class JfbymClient:
    """云码识别客户端。默认读 ``JFBYM_TOKEN`` / ``JFBYM_API_BASE``。"""

    def __init__(
        self,
        *,
        token: str | None = None,
        api_base: str | None = None,
        timeout_sec: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._cfg = load_jfbym_config(
            token=token, api_base=api_base, timeout_sec=timeout_sec
        )
        # Session：连接复用；单测可注入 mock session
        self._session = session or requests.Session()

    @property
    def token_configured(self) -> bool:
        return bool(str(self._cfg.get("token") or "").strip())

    @property
    def config_public(self) -> dict[str, Any]:
        tok = str(self._cfg.get("token") or "")
        masked = (
            f"{tok[:4]}…{tok[-4:]}" if len(tok) > 8 else ("***" if tok else "")
        )
        return {
            "api_base": self._cfg["api_base"],
            "timeout_sec": self._cfg["timeout_sec"],
            "token": masked,
            "token_configured": self.token_configured,
        }

    def _url(self, path: str) -> str:
        return f"{self._cfg['api_base']}{path}"

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = self._url(path)
        try:
            resp = self._session.post(
                url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=float(self._cfg["timeout_sec"]),
            )
        except requests.RequestException as exc:
            raise JfbymError(f"云码 HTTP 请求失败: {exc}") from exc
        if resp.status_code != 200:
            raise JfbymError(
                f"云码 HTTP {resp.status_code}: {(resp.text or '')[:200]}"
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise JfbymError(
                f"云码响应非 JSON: {(resp.text or '')[:200]}"
            ) from exc
        if not isinstance(body, dict):
            raise JfbymError(f"云码响应类型异常: {type(body)!r}")
        return body

    def custom_api(self, payload: dict[str, Any]) -> dict[str, Any]:
        """原始 ``/api/YmServer/customApi``；自动补 token（可被 payload 覆盖）。"""
        body = dict(payload)
        if not str(body.get("token") or "").strip():
            body["token"] = require_token(self._cfg)
        else:
            # 仍确保配置侧有记录
            require_token({"token": body["token"]})
        return self._post_json("/api/YmServer/customApi", body)

    def recognize(
        self,
        image: str | bytes | Path,
        *,
        type_id: str,
        extra: str | None = None,
        token: str | None = None,
    ) -> str:
        """通用单图识别。返回 ``data.data`` 字符串。

        ``type_id`` 见 ``taskhub_jfbym.types`` 或用户中心产品列表。
        """
        tid = str(type_id or "").strip()
        if not tid:
            raise JfbymError("type_id 不能为空")
        payload: dict[str, Any] = {
            "token": (token or require_token(self._cfg)),
            "type": tid,
            "image": to_base64(image),
        }
        if extra is not None and str(extra).strip() != "":
            payload["extra"] = str(extra)
        raw = self.custom_api(payload)
        return parse_result_data(raw)

    def recognize_slider_distance(
        self,
        image: str | bytes | Path,
        *,
        type_id: str = captcha_types.DOUYIN_SLIDER_DISTANCE,
        extra: str | bool | None = None,
        token: str | None = None,
    ) -> float:
        """单图滑块截图：识别「滑块 → 正确缺口」的像素拖动距离。

        默认 type=``20225``（影刀抖店 / 双缺口截图）。

        约定（截图识别）
        ----------------
        - **单缺口**（如腾讯 ``20110``）：传 ``extra=True`` → 请求体 ``extra=true``。
        - **双缺口截图**（如抖店 ``20225``）：**不要传** ``extra``（默认 ``None``），
          否则易咬干扰口、距离错。
        - 返回值是**提交截图坐标系**下的水平像素距离，业务侧按宽缩放后拖动。
        """
        # True → "true"；False/None → 不带 extra 字段
        extra_val: str | None
        if extra is True:
            extra_val = "true"
        elif extra is False or extra is None:
            extra_val = None
        else:
            # 显式字符串仍透传，供少数非截图定制；调用方需自知语义
            extra_val = str(extra)
        text = self.recognize(
            image, type_id=type_id, extra=extra_val, token=token
        )
        try:
            distance = float(str(text).strip())
        except (TypeError, ValueError) as exc:
            raise JfbymError(f"滑块距离不是数值: {text!r}") from exc
        if not (distance == distance) or distance <= 0:  # NaN check
            raise JfbymError(f"滑块距离无效: {distance!r}")
        return distance

    def recognize_slider_pair(
        self,
        *,
        slide_image: str | bytes | Path,
        background_image: str | bytes | Path,
        type_id: str = captcha_types.SLIDER_GAP_PAIR,
        token: str | None = None,
    ) -> str:
        """滑块缺口类（官方双图）：``slide_image`` + ``background_image``。

        对照云码文档「滑块缺口类验证码」：
        - ``slide_image``：缺口小图（拼图块）base64
        - ``background_image``：背景大图 base64（**背景图需还原**，不要叠着拼图块）
        - ``type``：默认 ``22222``（``SLIDER_GAP_PAIR``）

        返回原始 ``data.data`` 字符串（常见为距离数字，或 ``[x,y]``）。
        """
        tid = str(type_id or "").strip() or captcha_types.SLIDER_GAP_PAIR
        # **字段名必须用 ``image`` / ``image2``**（2026-12-14 实测修正）。
        #
        # 原来传的是 ``slide_image`` / ``background_image``，云码直接回：
        #
        #     code=10001 msg=缺少参数image
        #
        # 也就是说这条「双图缺口」路径一直是**完全不可用**的——只要走到它
        # 就必然失败，然后调用方降级人工。受影响的调用方有三个：
        # ``solve_tencent_slider_with_jfbym``、``doudian/publish/human_gate``、
        # ``pdd/login`` 的滑块。
        #
        # 实测对照（type=22222，同一对图）：
        #   image + image2                 -> 10007 图片未识别成功  ← 参数正确
        #   slide_image + background_image -> 10001 缺少参数image    ← 字段名错
        #
        # 按云码文档：``image`` 是背景大图，``image2`` 是缺口小图（拼图块）。
        payload = {
            "token": (token or require_token(self._cfg)),
            "type": tid,
            "image": to_base64(background_image),
            "image2": to_base64(slide_image),
        }
        raw = self.custom_api(payload)
        return parse_result_data(raw)

    def recognize_slider_pair_distance(
        self,
        *,
        slide_image: str | bytes | Path,
        background_image: str | bytes | Path,
        type_id: str = captcha_types.SLIDER_GAP_PAIR,
        token: str | None = None,
    ) -> float:
        """双图滑块：返回水平拖动距离（像素，相对 ``background_image`` 坐标系）。

        默认 type=``22222``。解析答案：纯数字，或 ``[x, y]`` / ``[x]`` 取首项为 dx。
        """
        # json：标准库，解析 ``[x,y]`` 形答案。
        import json

        text = self.recognize_slider_pair(
            slide_image=slide_image,
            background_image=background_image,
            type_id=type_id,
            token=token,
        )
        raw = str(text or "").strip()
        if not raw:
            raise JfbymError("双图滑块答案为空")
        try:
            if raw.startswith("["):
                arr = json.loads(raw)
                if isinstance(arr, (list, tuple)) and arr:
                    distance = float(arr[0])
                else:
                    raise ValueError(f"列表答案无效: {raw!r}")
            else:
                # 偶发 "66,0" / "66 0"
                head = raw.replace("，", ",").split(",")[0].split()[0]
                distance = float(head)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise JfbymError(f"双图滑块距离不是数值: {text!r}") from exc
        if not (distance == distance) or distance <= 0:
            raise JfbymError(f"双图滑块距离无效: {distance!r}")
        return distance

    def recognize_click(
        self,
        image: str | bytes | Path,
        *,
        extra: str,
        type_id: str = captcha_types.CLICK_SELECT,
        token: str | None = None,
    ) -> str:
        """点选类：``extra`` 为要点的汉字/语义说明。"""
        if not str(extra or "").strip():
            raise JfbymError("点选验证码必须提供 extra（语义文字）")
        return self.recognize(
            image, type_id=type_id, extra=str(extra), token=token
        )

    def get_balance(self, *, token: str | None = None) -> dict[str, Any]:
        """查询用户积分等信息（``getUserInfoApi``，type=score）。"""
        payload = {
            "token": (token or require_token(self._cfg)),
            "type": captcha_types.USER_INFO_SCORE,
        }
        return self._post_json("/api/YmServer/getUserInfoApi", payload)
