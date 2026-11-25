# -*- coding: utf-8 -*-
"""飞书云文档 / 多维表附件下载。

职责
----
用 ``tenant_access_token`` 下载 ``file_token`` 对应文件，供上架素材 zip 落盘。
优先走开放平台：
``GET /open-apis/drive/v1/medias/{file_token}/download``

若调用方同时提供多维表附件里的 ``url``（extra），在 media 接口失败时可回退
对该 URL 带鉴权头再请求（部分租户附件链需要 token）。

知识点
------
- 多维表附件字段项通常含 ``file_token`` / ``name`` / ``url``
- 响应为二进制流；大文件用 stream 写盘，避免整包进内存两份

标准库 / 第三方
--------------
"""

from __future__ import annotations

# Path：保存路径。
from pathlib import Path

# typing：可选 auth。
from typing import Any

# requests：下载二进制。
import requests

from .auth import FeishuApiError, FeishuAuth


class FeishuMediaClient:
    """附件 / 素材下载客户端。"""

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        base_url: str = "https://open.feishu.cn",
        timeout: float = 120,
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

    def _auth_headers(self) -> dict[str, str]:
        token = self.auth.get_tenant_access_token()
        return {"Authorization": f"Bearer {token}"}

    def download_file(
        self,
        file_token: str,
        save_path: str | Path,
        *,
        extra_url: str | None = None,
    ) -> Path:
        """下载 ``file_token`` 到 ``save_path``（覆盖已存在文件）。

        :return: 最终文件 Path
        """
        token = (file_token or "").strip()
        if not token:
            raise FeishuApiError("file_token 为空")
        target = Path(save_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        media_url = (
            f"{self.base_url}/open-apis/drive/v1/medias/{token}/download"
        )
        headers = self._auth_headers()
        try:
            self._stream_to_file(media_url, headers, target)
            return target
        except FeishuApiError:
            if not extra_url:
                raise
        # 回退：带鉴权访问附件 url
        self._stream_to_file(str(extra_url), headers, target)
        return target

    def _stream_to_file(
        self,
        url: str,
        headers: dict[str, str],
        target: Path,
    ) -> None:
        resp = self.session.get(
            url,
            headers=headers,
            timeout=self.timeout,
            stream=True,
        )
        # 飞书失败时可能仍返回 JSON
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if resp.status_code != 200:
            raise FeishuApiError(
                f"下载失败 HTTP {resp.status_code}: {url}",
                body={"status": resp.status_code, "text": resp.text[:500]},
            )
        if "application/json" in content_type:
            try:
                body = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise FeishuApiError(
                    f"下载返回异常 JSON: {resp.text[:200]}"
                ) from exc
            if isinstance(body, dict) and body.get("code") not in (0, None):
                raise FeishuApiError(
                    f"下载业务失败: code={body.get('code')} msg={body.get('msg')}",
                    code=body.get("code"),
                    msg=body.get("msg"),
                    body=body,
                )
            # code==0 但 content-type json 极少见；仍当失败
            raise FeishuApiError(
                "下载接口返回 JSON 而非文件流",
                body=body if isinstance(body, dict) else {"raw": body},
            )

        with target.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)
        if target.stat().st_size <= 0:
            raise FeishuApiError(f"下载文件为空: {target}")
