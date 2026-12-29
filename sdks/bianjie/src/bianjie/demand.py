"""词根需求归类 / 词根分析接口封装。

职责
----
对齐产品需求分析页（ProductDevelopment / ProductMain）里 demandInsightApi 的调用：
把路径、HTTP 方法、字段名拼好，经 `BianjieClient` 打到 `biplugs` 网关，
成功时把 AES 密文 `data` 解密成明文结构。

为什么单独成模块，而不是全塞进 client.py？
    client 已负责登录、Session、双用途 get/post；demand 字段多、TX/DY 成对，
    独立文件方便对照前端 `demandInsightApi-*.js`，也避免 client 继续膨胀。

知识点
------
- 双网关：登录走 biprodapi；市场/词根数据走 biplugs（同 Cookie 域 `.ecbis.cn`）
- POST JSON：关键词类接口必须 `application/json`，form-urlencoded 会 400
- 响应解密：与登录密码同一 AES 密钥；前端 `decryptByAES`

标准库 / 第三方
--------------
- typing：标注 list/Any
- json：解密后尝试解析对象
"""

from __future__ import annotations

# json：把解密后的 UTF-8 文本解析成 dict/list；解析失败则原样返回字符串。
import json

# typing：类型标注。
from typing import Any

from .crypto import decrypt_by_aes

# 默认 plugs 网关；与前端 axios 未开 tower 时的基址一致。
DEFAULT_PLUGS_BASE = "https://biplugs.ecbis.cn/prod"


class DemandApiError(Exception):
    """demand 业务失败（HTTP 可能仍是 200，但 code != 0）。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        content: Any = None,
        trace: Any = None,
        body: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.content = content
        self.trace = trace
        self.body = body or {}


def _as_csv(value: str | list[str] | None) -> str:
    """商品类接口的 rootWordList/keyWord：前端用逗号拼接字符串。"""
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(str(x) for x in value)
    return str(value)


def _optional_shop_and_json(
    payload: dict[str, Any],
    *,
    shop_platform: str | None,
    shop_id: str | None,
    json_url: str | None,
) -> dict[str, Any]:
    if shop_platform:
        payload["shopPlatform"] = shop_platform
    if shop_id:
        payload["shopId"] = shop_id
    if json_url:
        payload["jsonUrl"] = json_url
    return payload


class DemandMixin:
    """混入 BianjieClient：提供词根相关方法。

    依赖宿主提供：
    - `plugs_base: str`
    - `get(path, params=..., base_url=...)`
    - `post(path, json=..., base_url=...)`
    - `is_auth_expired(body)`
    """

    plugs_base: str

    def _demand_get(self, path: str, params: dict[str, Any]) -> Any:
        resp = self.get(path, params=params, base_url=self.plugs_base)  # type: ignore[attr-defined]
        return self._parse_demand_response(resp)

    def _demand_post_json(self, path: str, body: dict[str, Any]) -> Any:
        resp = self.post(path, json=body, base_url=self.plugs_base)  # type: ignore[attr-defined]
        return self._parse_demand_response(resp)

    def _parse_demand_response(self, resp: Any) -> Any:
        """解析 demand JSON：鉴权码交给上层；业务失败抛 DemandApiError；成功则解密 data。"""
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise DemandApiError("demand response is not a JSON object", body={"raw": body})

        if self.is_auth_expired(body):  # type: ignore[attr-defined]
            # 与通用客户端一致：调用方可再走 request_with_relogin；此处仍抛业务错便于 CLI 分支。
            raise DemandApiError(
                f"session expired: code={body.get('code')}",
                code=body.get("code"),
                content=body.get("content"),
                trace=body.get("trace"),
                body=body,
            )

        code = body.get("code")
        try:
            code_i = int(code) if code is not None else None
        except (TypeError, ValueError):
            code_i = None
        if code_i != 0:
            # 已知风控/权限码：附带可操作说明（详见 docs/风控说明.md），避免误以为是拼参问题。
            hint = ""
            if code_i == 100013:
                hint = "（账号无市场数据权限，需管理员开通，客户端无法绕过）"
            elif code_i == 9901:
                hint = "（账号已被禁用，需联系管理员）"
            elif code_i == -7:
                hint = "（多端登录互踢：请固定单端 + 稳定 deviceId，避免重复 login）"
            raise DemandApiError(
                f"demand failed: code={code} content={body.get('content')}{hint}",
                code=code,
                content=body.get("content"),
                trace=body.get("trace"),
                body=body,
            )

        data = body.get("data")
        if data is None:
            return None
        if not isinstance(data, str):
            # 少数接口可能已是对象；原样返回。
            return data
        try:
            plain = decrypt_by_aes(data)
        except ValueError as exc:
            preview = data[:12] + "..." if len(data) > 12 else data
            raise DemandApiError(
                f"decrypt demand data failed: {exc}; cipher_prefix={preview}",
                code=code,
                content=body.get("content"),
                trace=body.get("trace"),
                body=body,
            ) from exc
        try:
            return json.loads(plain)
        except json.JSONDecodeError:
            return plain

    # ----- 词根需求归类 -----

    def root_key_list(
        self,
        *,
        platform: str,
        cate_id: str,
        date: str | int,
        dates_type: str | int,
        use_gpt: int | bool = 0,
        first_cate_id: str,
        shop_platform: str | None = None,
        shop_id: str | None = None,
        json_url: str | None = None,
    ) -> Any:
        """GET `/demand/rootKeyList`（淘系 TX）。"""
        params = _optional_shop_and_json(
            {
                "platform": platform,
                "cateId": cate_id,
                "date": date,
                "datesType": dates_type,
                "useGpt": int(use_gpt),
                "firstCateId": first_cate_id,
            },
            shop_platform=shop_platform,
            shop_id=shop_id,
            json_url=json_url,
        )
        return self._demand_get("/demand/rootKeyList", params)

    def root_key_list_by_dy(
        self,
        *,
        platform: str = "DY",
        cate_id: str,
        date: str | int,
        dates_type: str | int,
        use_gpt: int | bool = 0,
        first_cate_id: str,
        shop_platform: str | None = None,
        shop_id: str | None = None,
        json_url: str | None = None,
    ) -> Any:
        """GET `/demand/rootKeyListByDy`（抖音 DY）。"""
        params = _optional_shop_and_json(
            {
                "platform": platform,
                "cateId": cate_id,
                "date": date,
                "datesType": dates_type,
                "useGpt": int(use_gpt),
                "firstCateId": first_cate_id,
            },
            shop_platform=shop_platform,
            shop_id=shop_id,
            json_url=json_url,
        )
        return self._demand_get("/demand/rootKeyListByDy", params)

    def root_key_list_auto(self, *, platform: str, **kwargs: Any) -> Any:
        """按 platform 选择 TX/DY 归类接口。"""
        if str(platform).upper() == "DY":
            return self.root_key_list_by_dy(platform=platform, **kwargs)
        return self.root_key_list(platform=platform, **kwargs)

    # ----- 词根分析：关键词 -----

    def get_keyword_by_root(
        self,
        *,
        platform: str,
        cate_id: str,
        date: str | int,
        dates_type: str | int,
        root_word_list: list[str],
        use_ai: bool = False,
        json_url: str | None = None,
    ) -> Any:
        """POST JSON `/demand/getKeyWordByRoot`（TX）。rootWordList 必须是数组。"""
        body: dict[str, Any] = {
            "platform": platform,
            "cateId": cate_id,
            "date": date,
            "datesType": dates_type,
            "rootWordList": list(root_word_list),
            "useAi": bool(use_ai),
        }
        if json_url:
            body["jsonUrl"] = json_url
        return self._demand_post_json("/demand/getKeyWordByRoot", body)

    def get_dy_keyword_by_root(
        self,
        *,
        platform: str = "DY",
        cate_id: str,
        date: str | int,
        dates_type: str | int,
        root_word_list: list[str],
        use_ai: bool = False,
        json_url: str | None = None,
    ) -> Any:
        """POST JSON `/demand/getDyKeyWordByRoot`（DY）。"""
        body: dict[str, Any] = {
            "platform": platform,
            "cateId": cate_id,
            "date": date,
            "datesType": dates_type,
            "rootWordList": list(root_word_list),
            "useAi": bool(use_ai),
        }
        if json_url:
            body["jsonUrl"] = json_url
        return self._demand_post_json("/demand/getDyKeyWordByRoot", body)

    # ----- 词根分析：商品 -----

    def get_goods_info_by_root(
        self,
        *,
        platform: str,
        cate_id: str,
        month: str,
        dates_type: str | int,
        root_word_list: str | list[str],
    ) -> Any:
        """GET `/demand/getGoodsInfoByRoot`（TX，按词根）。month 形如 YYYY-MM。"""
        params = {
            "platform": platform,
            "cateId": cate_id,
            "month": month,
            "datesType": dates_type,
            "rootWordList": _as_csv(root_word_list),
        }
        return self._demand_get("/demand/getGoodsInfoByRoot", params)

    def get_dy_goods_info_by_dy_root(
        self,
        *,
        platform: str = "DY",
        cate_id: str,
        month: str,
        dates_type: str | int,
        root_word_list: str | list[str],
    ) -> Any:
        """GET `/demand/getDyGoodsInfoByDyRoot`（DY，按词根）。"""
        params = {
            "platform": platform,
            "cateId": cate_id,
            "month": month,
            "datesType": dates_type,
            "rootWordList": _as_csv(root_word_list),
        }
        return self._demand_get("/demand/getDyGoodsInfoByDyRoot", params)

    def get_goods_info_by_keyword(
        self,
        *,
        platform: str,
        cate_id: str,
        month: str,
        dates_type: str | int,
        root_word_list: str | list[str],
    ) -> Any:
        """GET `/demand/getGoodsInfoByKeyWord`（TX，按关键词）。"""
        params = {
            "platform": platform,
            "cateId": cate_id,
            "month": month,
            "datesType": dates_type,
            "rootWordList": _as_csv(root_word_list),
        }
        return self._demand_get("/demand/getGoodsInfoByKeyWord", params)

    def get_dy_goods_list_by_keyword(
        self,
        *,
        cate_id: str,
        start_date: str,
        end_date: str,
        days_type: str | int,
        key_word: str | list[str],
        platform: str = "DY",
    ) -> Any:
        """POST JSON `/demand/getDyGoodsListByKeyWord`（DY，按关键词）。"""
        body = {
            "platform": platform,
            "cateId": cate_id,
            "startDate": start_date,
            "endDate": end_date,
            "daysType": days_type,
            "keyWord": _as_csv(key_word),
        }
        return self._demand_post_json("/demand/getDyGoodsListByKeyWord", body)

    def get_pin_picture(
        self,
        *,
        key_word: str,
        page_now: int = 1,
        page_size: int = 100,
        bookmarks_list: list[Any] | None = None,
    ) -> Any:
        """POST JSON `/demand/getPinPicture`（拼图）。"""
        body: dict[str, Any] = {
            "keyWord": key_word,
            "pageNow": page_now,
            "pageSize": page_size,
        }
        if bookmarks_list is not None:
            body["bookmarksList"] = bookmarks_list
        return self._demand_post_json("/demand/getPinPicture", body)
