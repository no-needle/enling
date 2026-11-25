# -*- coding: utf-8 -*-
"""任务队列网关客户端（对照影刀上架应用 module3）。

协议
----
- GET  /tasks/next          取任务（长轮询）
- POST /tasks/ack           确认完成/失败
- GET  /task-statuses       只读查看
- POST /task-status         直接置状态
- POST /tasks/requeue       重新入队

鉴权：请求头 ``X-Auth-Token``；来自 ``TASKHUB_TOKEN`` 或兼容 ``GATEWAY_TOKEN``。
BASE_URL 不能带路径（写成 ``.../tasks`` 会导致后续 404）。

标准库
------
"""

from __future__ import annotations

# json：请求/响应体。
import json

# os：读 TASKHUB_* / GATEWAY_TOKEN。
import os

# typing：任务 dict。
from typing import Any

# urllib：标准库 HTTP，与影刀精简版一致、无额外依赖。
import urllib.error
import urllib.parse
import urllib.request


class TaskHubError(Exception):
    """网关调用失败。"""


def _resolve_base_url(base_url: str | None = None) -> str:
    raw = (base_url or os.getenv("TASKHUB_BASE_URL", "") or "").strip()
    if not raw:
        raise TaskHubError(
            "未设置 TASKHUB_BASE_URL（例如 https://hub.example.com，不要带路径）"
        )
    path = urllib.parse.urlparse(raw).path
    if path not in ("", "/"):
        raise TaskHubError(
            f"TASKHUB_BASE_URL 不能带路径，当前为 {raw!r}；只填到域名/端口"
        )
    return raw.rstrip("/")


def _resolve_token(token: str | None = None) -> str:
    return (
        token
        or os.getenv("TASKHUB_TOKEN", "")
        or os.getenv("GATEWAY_TOKEN", "")
        or ""
    ).strip()


class TaskHubClient:
    """任务队列 HTTP 客户端。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        default_timeout: float = 40,
    ) -> None:
        self.base_url = _resolve_base_url(base_url)
        self.token = _resolve_token(token)
        self.default_timeout = float(default_timeout)

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, "")}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)

        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Auth-Token"] = self.token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        wait = self.default_timeout if timeout is None else float(timeout)
        try:
            with urllib.request.urlopen(req, timeout=wait) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")
            except Exception:  # noqa: BLE001
                pass
            if exc.code == 204:
                return None
            if exc.code == 401:
                raise TaskHubError(
                    f"网关 401（{method} {path}）：{detail}；"
                    "请检查 TASKHUB_TOKEN / GATEWAY_TOKEN"
                ) from exc
            raise TaskHubError(
                f"网关 HTTP {exc.code}（{method} {path}）：{detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise TaskHubError(
                f"连不上网关 {self.base_url}：{exc.reason}"
            ) from exc

    def list_statuses(
        self,
        channel: str,
        shop: str,
        *,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """只读查看队列任务，不会取走。"""
        r = self._call(
            "GET",
            "/task-statuses",
            params={
                "channel": channel,
                "shop": shop,
                "status": status,
                "limit": limit,
            },
        )
        return list((r or {}).get("items") or [])

    def take_task(
        self,
        channel: str,
        shop: str,
        consumer: str,
        *,
        wait_seconds: float = 20,
    ) -> dict[str, Any] | None:
        """取一条任务；空队列返回 None。取走后服务端置「执行中」。"""
        r = self._call(
            "GET",
            "/tasks/next",
            params={
                "channel": channel,
                "shop": shop,
                "consumer": consumer,
                "timeout": wait_seconds,
            },
            timeout=float(wait_seconds) + 15,
        )
        if r is not None:
            r.setdefault("status", "执行中")
        return r

    def ack_task(
        self,
        task: dict[str, Any] | str,
        *,
        ok: bool = True,
        error: str = "",
    ) -> dict[str, Any] | None:
        """确认完成（ok=True）或异常（ok=False）。"""
        task_id = task.get("task_id") if isinstance(task, dict) else task
        if not task_id:
            raise TaskHubError("task 里没有 task_id")
        return self._call(
            "POST",
            "/tasks/ack",
            body={"task_id": task_id, "ok": bool(ok), "error": error or ""},
        )

    def set_status(
        self,
        channel: str,
        shop: str,
        link_no: str,
        status: str,
        *,
        note: str = "",
    ) -> dict[str, Any] | None:
        """按渠道+店铺+链接编号直接置状态。"""
        return self._call(
            "POST",
            "/task-status",
            body={
                "channel": channel,
                "shop": shop,
                "link_no": link_no,
                "status": status,
                "note": note,
            },
        )

    def requeue(
        self,
        channel: str,
        shop: str,
        link_no: str,
    ) -> dict[str, Any] | None:
        """把卡在「执行中」的任务重新入队。"""
        return self._call(
            "POST",
            "/tasks/requeue",
            body={"channel": channel, "shop": shop, "link_no": link_no},
        )
