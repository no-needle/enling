"""空闲 Worker 轮询协调更新，Git 和重启始终由本机执行。"""

# os：读取设备专用更新密钥。
import os
# uuid：真实进程重启才会产生新的运行标识。
from uuid import uuid4

# requests：更新控制接口拥有独立的设备身份头。
import requests

from common.taskhub import deploy_local


class UpdateAgent:
    def __init__(self, hub, device):
        self.hub = hub
        self.device = device
        self.key = os.getenv("TASKHUB_UPDATE_WORKER_KEY", "").strip()
        self.boot = uuid4().hex
        self.version = deploy_local.running_commit() if self.key else ""
        # 发送失败时保留反馈，下次轮询再发。
        self.feedback = {}

    def _request(self, **feedback):
        response = requests.post(
            f"{self.hub.base_url}/api/managed-update/poll",
            headers={"X-Auth-Token": self.hub.token, "X-Update-Key": self.key},
            json={"device": self.device, "boot": self.boot, "version": self.version, **feedback},
            timeout=8,
        )
        response.raise_for_status()
        return response.json()

    def poll(self):
        if not self.key:
            return
        command = self._request(**self.feedback)
        self.feedback = {}
        if not command:
            return
        batch = command["batch"]
        # 后台只指定代码目录，本机启动环境决定使用哪个重启任务。
        config = {**command["config"], "service": os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip()}
        try:
            if command["action"] == "prepare":
                target = deploy_local.prepare(config, command["target"])
                self.feedback = {"batch": batch, "report": "prepared", "target": target}
            elif command["action"] == "apply":
                deploy_local.apply(config, command["target"])
                self._request(batch=batch, report="restarting")
                deploy_local.restart(config)
        except (RuntimeError, ValueError, OSError) as exc:
            self.feedback = {"batch": batch, "error": str(exc)[:512]}
