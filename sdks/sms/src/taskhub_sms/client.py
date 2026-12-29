"""企业验证客户端。设备只查询自身发起的验证状态，不读取短信数据库或平台验证码。"""
import os  # 从设备部署环境读取身份，业务参数不能指定其他设备。
import re  # 限制状态查询使用服务端分配的请求标识。
from urllib.parse import urlsplit  # 非本机服务只允许 HTTPS，避免明文携带设备密钥。

import requests  # 使用带超时的 HTTP 请求，禁止跨地址重定向。

from taskhub_gateway import TaskHubClient
from .code import SmsCodeError


class VerificationClient:
    """复用设备网关与设备密钥。结果来自企业渠道，平台登录仍以官方会话为准。"""

    def __init__(self):
        hub = TaskHubClient()
        target = urlsplit(hub.base_url)
        if target.scheme != "https" and not (
            target.scheme == "http" and target.hostname in ("127.0.0.1", "localhost", "::1")
        ):
            raise SmsCodeError("远程验证服务必须使用 HTTPS")
        self._url = hub.base_url + "/api/worker/sms/requests"
        self._device = (os.getenv("DEVICE_ID") or os.getenv("SCHEDULER_DEVICE_ID") or "").strip()
        key = os.getenv("TASKHUB_UPDATE_WORKER_KEY", "").strip()
        if not self._device or len(key) < 24:
            raise SmsCodeError("验证服务需要设备编号和设备密钥")
        self._headers = {"X-Auth-Token": hub.token or "", "X-Update-Key": key}

    def _call(self, method, path, body=None):
        try:
            response = requests.request(method, self._url + path, params={"device": self._device},
                                        headers=self._headers, json=body, timeout=10, allow_redirects=False)
            if response.status_code != 200:
                raise SmsCodeError(f"验证服务拒绝请求，HTTP {response.status_code}")
            data = response.json()
        except (requests.RequestException, ValueError):
            # 请求可能已提交，不自动重试创建和消费操作。
            raise SmsCodeError("验证服务响应异常，请先核对请求状态") from None
        if not isinstance(data, dict) or not isinstance(data.get("status"), str):
            raise SmsCodeError("验证服务状态格式不正确")
        return data

    def start(self, line: str, platform: str, scene: str = "login") -> dict:
        """预留线路，调用方须让授权渠道在验证结果中原样返回 request_id。"""
        return self._call("POST", "", {"line": line, "platform": platform, "scene": scene})

    @staticmethod
    def _path(request_id):
        if not re.fullmatch("[0-9a-f]{32}", request_id):
            raise SmsCodeError("验证请求编号无效")
        return "/" + request_id

    def status(self, request_id: str) -> dict:
        """只查询本设备状态，未知结果交由人工确认。"""
        return self._call("GET", self._path(request_id))

    def consume(self, request_id: str) -> dict:
        """由服务端原子确认，一次成功后不允许二次消费。"""
        return self._call("POST", self._path(request_id) + "/consume")
