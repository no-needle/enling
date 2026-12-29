"""飞书多维表（Bitable）标准操作。

职责
----
封装开放平台 bitable v1 常用接口，供边界 BI、其它业务共用：
- 单条：create_record / get_record / update_record / delete_record
- 列表：list_records（分页）
- 批量：batch_create / batch_update / batch_delete

知识点
------
- 鉴权头：`Authorization: Bearer {tenant_access_token}`
- 单条新增/更新 body：`{"fields": {...}}`；查/改/删路径带 `record_id`
- 批量接口单次有条数上限（官方常见 500）；大列表由上层自行分块

标准库 / 第三方
--------------
- typing：标注
- urllib.parse.urlencode：可选，GET query 由 requests params 处理
- requests：HTTP
"""

from __future__ import annotations

from typing import Any

import requests

from .auth import FeishuApiError, FeishuAuth


class BitableClient:
    """多维表客户端：持有 FeishuAuth，对指定 app_token/table_id 读写。"""

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        base_url: str = "https://open.feishu.cn",
        timeout: float = 30,
        session: requests.Session | None = None,
        auth: FeishuAuth | None = None,
    ) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.auth = auth or FeishuAuth(
            app_id,
            app_secret,
            base_url=self.base_url,
            timeout=timeout,
            session=self.session,
        )

    def _headers(self) -> dict[str, str]:
        token = self.auth.get_tenant_access_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def _url(self, app_token: str, table_id: str, suffix: str = "") -> str:
        base = (
            f"{self.base_url}/open-apis/bitable/v1/apps/"
            f"{app_token}/tables/{table_id}/records"
        )
        return base + suffix

    def _parse(self, resp: requests.Response) -> dict:
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict) or body.get("code") != 0:
            raise FeishuApiError(
                f"bitable failed: code={body.get('code') if isinstance(body, dict) else None} "
                f"msg={body.get('msg') if isinstance(body, dict) else None}",
                code=body.get("code") if isinstance(body, dict) else None,
                msg=body.get("msg") if isinstance(body, dict) else None,
                body=body if isinstance(body, dict) else {"raw": body},
            )
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def list_records(
        self,
        app_token: str,
        table_id: str,
        *,
        page_size: int = 100,
        filter: str | None = None,
        max_pages: int | None = 100,
    ) -> list[dict[str, Any]]:
        """分页拉取全部记录（受 max_pages 保护），返回 items 列表。

        filter：飞书筛选公式字符串，例如 `CurrentValue.[销售渠道] = "抖音"`。
        具体字段名以表结构为准。
        """
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        # None 表示跟随飞书游标直到最后一页。保留旧调用的页数边界。
        seen = set()
        pages = 0
        while max_pages is None or pages < max_pages:
            pages += 1
            params: dict[str, Any] = {"page_size": page_size}
            if page_token:
                params["page_token"] = page_token
            if filter:
                params["filter"] = filter
            resp = self.session.get(
                self._url(app_token, table_id),
                headers=self._headers(),
                params=params,
                timeout=self.timeout,
            )
            data = self._parse(resp)
            chunk = data.get("items") or []
            if max_pages is None and not isinstance(data.get("items", []), list):
                raise ValueError("飞书返回的记录列表格式错误")
            if isinstance(chunk, list):
                items.extend(chunk)
            if not data.get("has_more"):
                break
            page_token = data.get("page_token") or None
            if max_pages is None:
                # 游标异常时禁止将残缺列表交给下游，也避免无限请求同一页。
                if not isinstance(page_token, str) or not page_token or page_token in seen:
                    raise ValueError("飞书分页游标缺失或重复，请重新查询")
                seen.add(page_token)
            if not page_token:
                break
        return items

    def create_record(
        self,
        app_token: str,
        table_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        """新增单条记录。fields 为字段名→值；返回 data（含 record）。"""
        resp = self.session.post(
            self._url(app_token, table_id),
            headers=self._headers(),
            json={"fields": fields},
            timeout=self.timeout,
        )
        return self._parse(resp)

    def get_record(
        self,
        app_token: str,
        table_id: str,
        record_id: str,
    ) -> dict[str, Any]:
        """按 record_id 查询单条记录。"""
        resp = self.session.get(
            self._url(app_token, table_id, f"/{record_id}"),
            headers=self._headers(),
            timeout=self.timeout,
        )
        return self._parse(resp)

    def update_record(
        self,
        app_token: str,
        table_id: str,
        record_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        """更新单条记录（PUT）。只传需要改的 fields。"""
        resp = self.session.put(
            self._url(app_token, table_id, f"/{record_id}"),
            headers=self._headers(),
            json={"fields": fields},
            timeout=self.timeout,
        )
        return self._parse(resp)

    def delete_record(
        self,
        app_token: str,
        table_id: str,
        record_id: str,
    ) -> dict[str, Any]:
        """删除单条记录。"""
        resp = self.session.delete(
            self._url(app_token, table_id, f"/{record_id}"),
            headers=self._headers(),
            timeout=self.timeout,
        )
        return self._parse(resp)

    def batch_create_records(
        self,
        app_token: str,
        table_id: str,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """批量新增。records 形如 `[{"fields": {...}}, ...]`。"""
        resp = self.session.post(
            self._url(app_token, table_id, "/batch_create"),
            headers=self._headers(),
            json={"records": records},
            timeout=self.timeout,
        )
        return self._parse(resp)

    def batch_update_records(
        self,
        app_token: str,
        table_id: str,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """批量更新。records 形如 `[{"record_id": "...", "fields": {...}}, ...]`。"""
        resp = self.session.post(
            self._url(app_token, table_id, "/batch_update"),
            headers=self._headers(),
            json={"records": records},
            timeout=self.timeout,
        )
        return self._parse(resp)

    def batch_delete_records(
        self,
        app_token: str,
        table_id: str,
        record_ids: list[str],
    ) -> dict[str, Any]:
        """批量删除。"""
        resp = self.session.post(
            self._url(app_token, table_id, "/batch_delete"),
            headers=self._headers(),
            json={"records": record_ids},
            timeout=self.timeout,
        )
        return self._parse(resp)
