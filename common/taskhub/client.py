# -*- coding: utf-8 -*-
"""任务队列网关客户端（对照影刀上架应用 module3）。

协议
----
业务商品队列（抖店上架等）
- GET  /tasks/next          取商品任务（channel + shop + consumer）
- POST /tasks/ack           确认完成/失败
- GET  /task-statuses       只读查看
- POST /task-status         直接置状态
- POST /tasks/requeue       重新入队

设备调度队列（多脚本 / 多平台）
- GET  /dispatch/next       按 device_id 取调度消息（job + payload）
- POST /dispatch/ack        确认调度任务完成/失败
- POST /dispatch/renew      执行中按 run_id 延长租约
- POST /tasks/renew         商品队列执行中按 run_id 延长租约

鉴权：请求头 ``X-Auth-Token``；来自 ``TASKHUB_TOKEN`` 或兼容 ``GATEWAY_TOKEN``。
BASE_URL 不能带路径（写成 ``.../tasks`` 会导致后续 404）。

标准库
------
"""

from __future__ import annotations

# http.client：识别 HTTP 响应尚未读完时连接就关闭的情况。
from http.client import IncompleteRead

# json：请求/响应体。
import json

# os：读 TASKHUB_* / GATEWAY_TOKEN。
import os

# time：ack / 续租失败后的短退避。
import time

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
        except (OSError, IncompleteRead) as exc:
            # Server 重启可能在读取响应时直接抛出 WinError 10054 等异常。
            # 统一交给调度器已有的退避重试，并让续租按网络故障判断。
            raise TaskHubError(f"连不上网关 {self.base_url}：{exc}") from exc

    def _call_with_retry(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        attempts: int = 3,
    ) -> dict[str, Any] | None:
        """网络错误或 5xx 时重试。4xx 直接抛出，避免把参数错误当成暂时故障。"""
        last: TaskHubError | None = None
        for index in range(max(1, attempts)):
            try:
                return self._call(method, path, body=body)
            except TaskHubError as exc:
                last = exc
                text = str(exc)
                retryable = "连不上网关" in text or "网关 HTTP 5" in text
                if not retryable or index + 1 >= attempts:
                    raise
                time.sleep(min(2 ** index, 4))
        raise last or TaskHubError(f"网关调用失败 {method} {path}")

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
        """取一条**业务商品**任务；空队列返回 None。取走后服务端置「执行中」。

        设备级多脚本调度请用 ``take_dispatch_task``。
        """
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
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        """确认业务商品任务完成（ok=True）或异常（ok=False）。"""
        task_id = task.get("task_id") if isinstance(task, dict) else task
        if not task_id:
            raise TaskHubError("task 里没有 task_id")
        if run_id is None and isinstance(task, dict):
            run_id = str(task.get("run_id") or "").strip() or None
        body: dict[str, Any] = {
            "task_id": task_id,
            "ok": bool(ok),
            "error": error or "",
        }
        if run_id:
            body["run_id"] = run_id
        return self._call_with_retry("POST", "/tasks/ack", body=body)

    def take_dispatch_task(
        self,
        device_id: str,
        *,
        wait_seconds: float = 20,
    ) -> dict[str, Any] | None:
        """按设备取一条**调度**任务；空队列返回 None。

        期望响应（与 ``apps/jobs/*.json`` 同形，多 ``task_id`` / ``device_id``）::

            {
              "task_id": "...",
              "job": "doudian_publish",
              "device_id": "waai004",
              "payload": { ... },
              "env_packages": ["doudian"]
            }

        网关路径：``GET /dispatch/next?device_id=&timeout=``（需网关同步支持）。
        """
        did = (device_id or "").strip()
        if not did:
            raise TaskHubError("device_id 不能为空")
        r = self._call(
            "GET",
            "/dispatch/next",
            params={
                "device_id": did,
                "timeout": wait_seconds,
            },
            timeout=float(wait_seconds) + 15,
        )
        if r is not None:
            r.setdefault("status", "执行中")
            r.setdefault("device_id", did)
        return r

    def ack_dispatch_task(
        self,
        task: dict[str, Any] | str,
        *,
        ok: bool = True,
        error: str = "",
        result: Any = None,
        leased_until: str | None = None,
        skipped: bool = False,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        """确认调度任务完成/失败。网络失败会重试。

        网关路径：``POST /dispatch/ack``。
        """
        task_id = task.get("task_id") if isinstance(task, dict) else task
        if not task_id:
            raise TaskHubError("dispatch task 里没有 task_id")
        if run_id is None and isinstance(task, dict):
            run_id = str(task.get("run_id") or "").strip() or None
        if leased_until is None and isinstance(task, dict):
            leased_until = task.get("leased_until")
        body: dict[str, Any] = {
            "task_id": task_id,
            "ok": bool(ok),
            "skipped": bool(skipped),
            "error": error or "",
        }
        if result is not None:
            body["result"] = result
        if leased_until:
            body["leased_until"] = leased_until
        if run_id:
            body["run_id"] = run_id
        return self._call_with_retry("POST", "/dispatch/ack", body=body)

    def renew_dispatch_lease(self, task_id: str, run_id: str) -> dict[str, Any] | None:
        """按本次 run_id 延长调度租约。"""
        return self._call(
            "POST",
            "/dispatch/renew",
            body={"task_id": task_id, "run_id": run_id},
        )

    def renew_product_lease(self, task_id: str, run_id: str) -> dict[str, Any] | None:
        """按本次 run_id 延长商品队列租约。"""
        return self._call(
            "POST",
            "/tasks/renew",
            body={"task_id": task_id, "run_id": run_id, "ok": True},
        )

    def heartbeat_device(
        self,
        device_id: str,
        *,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """上报设备主机心跳（``POST /api/heartbeat/device``）。"""
        did = (device_id or "").strip()
        if not did:
            raise TaskHubError("device_id 不能为空")
        return self._call(
            "POST",
            "/api/heartbeat/device",
            body={"device_id": did, "meta": meta or {}},
        )

    def heartbeat_rpa(
        self,
        device_id: str,
        *,
        service: str = "scheduler",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """上报设备上 RPA/调度服务心跳（``POST /api/heartbeat/rpa``）。"""
        did = (device_id or "").strip()
        if not did:
            raise TaskHubError("device_id 不能为空")
        return self._call(
            "POST",
            "/api/heartbeat/rpa",
            body={
                "device_id": did,
                "service": (service or "scheduler").strip() or "scheduler",
                "meta": meta or {},
            },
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


def normalize_dispatch_envelope(raw: dict[str, Any]) -> dict[str, Any]:
    """把网关原始调度消息规范成 ``{task_id, job, device_id, payload, env_packages}``。

    兼容：顶层扁平字段（无 ``payload`` 键时，除保留字段外进 payload）。
    """
    if not isinstance(raw, dict):
        raise TaskHubError("调度消息必须是 JSON 对象")

    task_id = str(raw.get("task_id") or "").strip()
    job = str(raw.get("job") or "").strip()
    device_id = str(raw.get("device_id") or "").strip()
    if not job:
        raise TaskHubError("调度消息缺少 job")

    reserved = frozenset(
        {
            "task_id",
            "job",
            "device_id",
            "payload",
            "env_packages",
            "packages",
            "status",
        }
    )
    if "payload" in raw:
        payload = raw.get("payload")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise TaskHubError("调度消息 payload 必须是对象")
        payload = dict(payload)
    else:
        payload = {k: v for k, v in raw.items() if k not in reserved}

    env_packages: list[str] = []
    for key in ("env_packages", "packages"):
        val = raw.get(key)
        if val is None:
            continue
        if isinstance(val, str) and val.strip():
            env_packages = [val.strip()]
        elif isinstance(val, list):
            env_packages = [str(x).strip() for x in val if str(x).strip()]
        else:
            raise TaskHubError(f"{key} 须为字符串或字符串列表")
        break

    return {
        "task_id": task_id,
        "job": job,
        "device_id": device_id,
        "payload": payload,
        "env_packages": env_packages,
    }
