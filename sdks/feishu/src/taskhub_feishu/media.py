# -*- coding: utf-8 -*-
"""飞书云文档 / 多维表附件下载。

职责
----
用 ``tenant_access_token`` 下载 ``file_token`` 对应文件，供上架素材 zip 落盘。
优先走开放平台：
``GET /open-apis/drive/v1/medias/{file_token}/download``

若调用方同时提供多维表附件里的 ``url``（extra），在 media 接口失败时可回退
对该 URL 带鉴权头再请求（部分租户附件链需要 token）。

大 zip 易遇读超时：默认超时加长，并对超时/连接错误做有限次重试；
最终仍失败时统一抛 ``FeishuApiError``，便于上架循环捕获后继续下一单。

知识点
------
- 多维表附件字段项通常含 ``file_token`` / ``name`` / ``url``
- 响应为二进制流；大文件用 stream 写盘，避免整包进内存两份
- ``timeout`` 传给 requests 时可用 ``(connect, read)`` 二元组

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读 FEISHU_MEDIA_TIMEOUT / 重试次数。
import os

# time：重试间隔。
import time

# Path：保存路径。
from pathlib import Path

# typing：可选 auth。
from typing import Any

# requests：下载二进制；捕获 Timeout / ConnectionError。
import requests

from taskhub_gateway.lease import LeaseLost, ensure_lease

from .auth import FeishuApiError, FeishuAuth


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class FeishuMediaClient:
    """附件 / 素材下载客户端。"""

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        base_url: str = "https://open.feishu.cn",
        timeout: float | tuple[float, float] | None = None,
        session: requests.Session | None = None,
        auth: FeishuAuth | None = None,
        max_retries: int | None = None,
        retry_backoff_sec: float | None = None,
    ) -> None:
        self.session = session or requests.Session()
        # 默认 (连接 30s, 读 300s)：大 zip 流式下载中途卡住时读超时更宽裕
        if timeout is None:
            connect = _env_float("FEISHU_MEDIA_CONNECT_TIMEOUT", 30.0)
            read = _env_float("FEISHU_MEDIA_TIMEOUT", 300.0)
            self.timeout: float | tuple[float, float] = (connect, read)
        else:
            self.timeout = timeout
        # 鉴权请求仍用较短超时，避免拿 token 也被 300s 拖住
        auth_timeout = (
            self.timeout[0]
            if isinstance(self.timeout, tuple)
            else min(float(self.timeout), 60.0)
        )
        self.base_url = base_url.rstrip("/")
        self.auth = auth or FeishuAuth(
            app_id,
            app_secret,
            base_url=self.base_url,
            timeout=auth_timeout,
            session=self.session,
        )
        self.max_retries = (
            max_retries
            if max_retries is not None
            else max(0, _env_int("FEISHU_MEDIA_MAX_RETRIES", 3))
        )
        self.retry_backoff_sec = (
            retry_backoff_sec
            if retry_backoff_sec is not None
            else max(0.0, _env_float("FEISHU_MEDIA_RETRY_BACKOFF", 2.0))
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

        先 medias 接口，失败再试 ``extra_url``；超时/断连按 ``max_retries`` 重试。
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
        ensure_lease()
        headers = self._auth_headers()
        urls: list[str] = [media_url]
        if extra_url and str(extra_url).strip():
            urls.append(str(extra_url).strip())

        last_err: BaseException | None = None
        attempts = self.max_retries + 1
        for attempt in range(1, attempts + 1):
            for url in urls:
                # 取消后不再发起备用地址或下一次重试。
                ensure_lease()
                try:
                    # 每次尝试前清掉半截文件，避免坏 zip
                    if target.exists():
                        target.unlink(missing_ok=True)
                    self._stream_to_file(url, headers, target)
                    return target
                except LeaseLost:
                    target.unlink(missing_ok=True)
                    raise
                except FeishuApiError as exc:
                    last_err = exc
                    # 业务/HTTP 明确失败：换下一个 url；本轮 urls 用尽再决定是否重试
                    continue
                except (requests.Timeout, requests.ConnectionError) as exc:
                    last_err = exc
                    continue
            if attempt < attempts:
                time.sleep(self.retry_backoff_sec * attempt)

        detail = str(last_err) if last_err else "unknown"
        raise FeishuApiError(
            f"下载失败（已重试 {self.max_retries} 次）: {detail}",
            body={"file_token": token, "last_error": detail},
        ) from last_err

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
        try:
            self._write_response(resp, url, target)
        finally:
            # 包括业务错误和取消，均及时归还 HTTP 连接。
            resp.close()

    def _write_response(self, resp: requests.Response, url: str, target: Path) -> None:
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

        try:
            # 大文件按块写入。定期向网关校验本轮租约，避免每块都发请求。
            next_check = time.monotonic() + 5
            with target.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if time.monotonic() >= next_check:
                        ensure_lease()
                        next_check = time.monotonic() + 5
                    if chunk:
                        fh.write(chunk)
            ensure_lease()
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
            # 半截文件删掉，交给上层重试
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            if isinstance(exc, requests.exceptions.ChunkedEncodingError):
                # 响应体提前结束属于传输中断，交给下载入口已有的连接错误重试分支。
                raise requests.ConnectionError("飞书素材响应体提前结束") from exc
            raise
        if target.stat().st_size <= 0:
            raise FeishuApiError(f"下载文件为空: {target}")
