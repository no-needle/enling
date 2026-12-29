"""空闲执行器按管理员指定版本同步插件。只通过受信任的本地或 HTTPS 网关获取代码。"""
import logging
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit

import requests
import enling_plugins as pkg


class PluginAgent:
    def __init__(self, hub, device):
        self.hub = hub
        self.device = device
        self.next_check = 0
        self.key = os.getenv("TASKHUB_UPDATE_WORKER_KEY", "")
        self.enabled = os.getenv("ENLING_PLUGIN_SYNC") == "1"

    def call(self, path, **params):
        url = self.hub.base_url.rstrip("/") + "/api/plugins/device/" + path
        parsed = urlsplit(url)
        if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("插件下载需要 HTTPS")
        with requests.request("POST" if path in ("report", "applications/report") else "GET", url,
                              params=dict(device=self.device, **params),
                              headers={"X-Auth-Token": self.hub.token, "X-Update-Key": self.key},
                              timeout=25, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError("插件请求失败 %s" % response.status_code)
            if path == "applications/download":
                data = response.raw.read(32 * 1024 * 1024 + 1, decode_content=True)
                if len(data) > 32 * 1024 * 1024:
                    raise ValueError("应用包过大")
                return data
            if path != "download":
                return response.json()
            data = response.raw.read(pkg.LIMIT + 1, decode_content=True)
            if len(data) > pkg.LIMIT:
                raise ValueError("插件超过大小限制")
            return data

    def sync(self, item):
        name = pkg.check(item["id"], pkg.NAME)
        version = pkg.check(item["version"], pkg.VERSION)
        sha = pkg.check(item["sha"], "[a-f0-9]{64}")
        pack = pkg.root() / name / (version + ".enplugin")
        if pack.exists() and pkg.digest(pack.read_bytes()) == sha:
            # 即便版本未变也重新核对信任策略，避免公钥轮换后仍报告旧包可用。
            pkg.activate(name, version, sha)
            return
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "package"
            path.write_bytes(self.call("download", sha=sha))
            if pkg.digest(path.read_bytes()) != sha:
                raise ValueError("下载摘要不匹配")
            meta = pkg.inspect_package(path)
            if (meta["id"], meta["version"]) != (name, version):
                raise ValueError("发布信息与安装包不一致")
            pkg.install(str(path), sha)

    def poll(self):
        if not self.enabled or not self.key or time.monotonic() < self.next_check:
            return
        self.next_check = time.monotonic() + 60
        # 更新服务不可用时保留当前激活版本，不阻止原有任务继续运行。
        log = logging.getLogger(__name__)
        try:
            for item in self.call("plan"):
                try:
                    self.sync(item)
                    ok = True
                except Exception as exc:
                    log.warning("插件安装失败 %s %s", item.get("id"), type(exc).__name__)
                    ok = False
                self.call("report", sha=item["sha"], ok=ok)
        except Exception as exc:
            log.warning("插件同步未完成 %s", type(exc).__name__)
