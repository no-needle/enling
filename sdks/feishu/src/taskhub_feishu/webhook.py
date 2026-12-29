# -*- coding: utf-8 -*-
"""飞书群自定义机器人 Webhook 通知。

协议
----
``POST`` 群机器人地址（形如 ``.../open-apis/bot/v2/hook/<token>``），
body 为 ``msg_type`` + ``content``。成功时响应 JSON ``code == 0``。

配置（当前应用的 ``.env``，禁止把真实 hook 写进代码）
----------------------------------------------
- ``FEISHU_WEBHOOK_URL``：默认群
- ``FEISHU_WEBHOOK_<CHANNEL>``：按场景命名，如 ``FEISHU_WEBHOOK_ALERT``

知识点
------
- Webhook **不**走 ``tenant_access_token``；与 ``FeishuAuth`` / 多维表鉴权独立
- 文本过长会被飞书截断；告警宜短标题 + 关键字段
"""

from __future__ import annotations

# os：读 FEISHU_WEBHOOK_*。
import os

# re：规范化 channel 名。
import re

# typing：响应与行内容。
from typing import Any

# requests：POST webhook。
import requests

_CHANNEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class FeishuWebhookError(Exception):
    """Webhook 发送失败或配置缺失。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        body: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.body = body or {}


def _env(name: str) -> str:
    return (os.getenv(name, "") or "").strip()


def resolve_webhook_url(channel: str | None = None) -> str:
    """解析 Webhook URL：指定 channel → 命名变量 → 默认 ``FEISHU_WEBHOOK_URL``。"""
    name = (channel or "").strip()
    if name:
        if not _CHANNEL_RE.match(name):
            raise FeishuWebhookError(
                f"非法 channel={name!r}；仅允许字母开头的字母数字下划线"
            )
        keyed = _env(f"FEISHU_WEBHOOK_{name.upper()}")
        if keyed:
            return keyed
    default = _env("FEISHU_WEBHOOK_URL")
    if default:
        return default
    if name:
        raise FeishuWebhookError(
            f"未配置 FEISHU_WEBHOOK_{name.upper()}，且无 FEISHU_WEBHOOK_URL 回落"
        )
    raise FeishuWebhookError("未配置 FEISHU_WEBHOOK_URL")


class FeishuWebhookClient:
    """群机器人 Webhook 客户端。"""

    def __init__(
        self,
        *,
        url: str | None = None,
        channel: str | None = None,
        timeout: float = 15,
    ) -> None:
        self.url = (url or "").strip() or resolve_webhook_url(channel)
        self.timeout = float(timeout)

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = requests.post(self.url, json=payload, timeout=self.timeout)
        except requests.RequestException:
            # requests 的异常及其原因链可能包含带密钥的完整请求路径。
            raise FeishuWebhookError("Webhook 请求失败，请检查网络和机器人配置") from None
        try:
            data = resp.json()
        except ValueError:
            raise FeishuWebhookError(f"Webhook 响应非 JSON HTTP {resp.status_code}") from None
        if not isinstance(data, dict):
            raise FeishuWebhookError("Webhook 响应不是对象")
        # 仅保留数值状态，错误响应可能原样回显地址或发送内容。
        raw = data.get("code", data.get("StatusCode"))
        code = int(raw) if re.fullmatch(r"-?[0-9]{1,9}", str(raw)) else None
        if resp.status_code >= 400:
            raise FeishuWebhookError(f"Webhook HTTP {resp.status_code}", code=code)
        if raw is not None and code != 0:
            raise FeishuWebhookError("Webhook 业务失败", code=code)
        return data

    def send_text(self, text: str) -> dict[str, Any]:
        """发送纯文本。"""
        body = str(text or "")
        if not body.strip():
            raise FeishuWebhookError("text 不能为空")
        return self._post(
            {"msg_type": "text", "content": {"text": body}}
        )

    def send_post(
        self,
        title: str,
        content_lines: list[str] | None = None,
    ) -> dict[str, Any]:
        """发送简易 post 富文本（标题 + 多行文本）。"""
        title_text = str(title or "").strip() or "通知"
        lines = content_lines or []
        zh_blocks: list[list[dict[str, Any]]] = []
        for line in lines:
            text = str(line or "")
            if not text:
                continue
            zh_blocks.append([{"tag": "text", "text": text + "\n"}])
        if not zh_blocks:
            zh_blocks.append([{"tag": "text", "text": title_text}])
        return self._post(
            {
                "msg_type": "post",
                "content": {
                    "post": {
                        "zh_cn": {
                            "title": title_text,
                            "content": zh_blocks,
                        }
                    }
                },
            }
        )


def notify_text(
    text: str,
    *,
    channel: str | None = None,
    url: str | None = None,
    strict: bool = True,
) -> dict[str, Any] | None:
    """便捷发送文本；``strict=False`` 且未配置 URL 时返回 None（跳过）。"""
    try:
        client = FeishuWebhookClient(url=url, channel=channel)
    except FeishuWebhookError:
        if not strict:
            return None
        raise
    return client.send_text(text)
