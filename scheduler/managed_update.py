"""空闲 Worker 执行本机更新，确认重启回执后调用计划任务或退出交由常驻管理器拉起。"""

# os：读取设备专用更新密钥以及本机授权的重启方式和任务名称。
import os
# uuid：真实进程重启才会产生新的运行标识。
from uuid import uuid4

# requests：更新控制接口拥有独立的设备身份头。
import requests

from taskhub_gateway import deploy_local


class UpdateAgent:
    def __init__(self, hub, device):
        self.hub = hub
        self.device = device
        self.key = os.getenv("TASKHUB_UPDATE_WORKER_KEY", "").strip()
        self.boot = uuid4().hex
        self.version = deploy_local.running_commit() if self.key else ""
        # 发送失败时保留反馈，下次轮询再发。
        self.feedback = {}
        self.restart_pending = None
        self._applied_batch = None

    def _request(self, **feedback):
        response = requests.post(
            f"{self.hub.base_url}/api/managed-update/poll",
            headers={"X-Auth-Token": self.hub.token, "X-Update-Key": self.key},
            json={"device": self.device, "boot": self.boot, "version": self.version, **feedback},
            timeout=8,
        )
        response.raise_for_status()
        return response.json()

    def _finish_restart(self):
        batch, config, mode = self.restart_pending
        # requests 的连接异常也是 OSError。让它冒泡给轮询循环，保留已安装状态，
        # 下次只补发回执，避免把上报超时误判为 Git 失败或重复执行安装。
        reply = self._request(batch=batch, report="restarting")
        if not isinstance(reply, dict):
            raise RuntimeError("网关未返回有效的重启回执")
        self.restart_pending = None
        # 更新中途管理员可能已经取消或重试。旧回执仍能收到 HTTP 200，
        # 必须尊重网关的废弃标记，防止上一个批次误触发下一次重启。
        if reply.get("action"):
            return
        if mode == "supervisor":
            # Windows 常驻启动任务通常设置为 IgnoreNew，重复 /Run 无法更换进程。
            # 仅本机明确配置了退出后自动重拉时，才通知调度循环执行正常收尾。
            return True
        try:
            deploy_local.restart(config)
        except (RuntimeError, ValueError, OSError) as exc:
            self.feedback = {"batch": batch, "error": str(exc)[:512]}

    def poll(self):
        """仅在常驻管理器应接管重启时返回 True，其余情况保持现有轮询行为。"""
        if not self.key:
            return
        if self.restart_pending:
            return self._finish_restart()
        command = self._request(**self.feedback)
        self.feedback = {}
        if not command or command.get("action") == "discard":
            return
        batch = command["batch"]
        # 后台只指定代码目录，本机启动环境决定使用哪个重启任务。
        config = {**command["config"], "service": os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip()}
        mode = os.getenv("TASKHUB_UPDATE_RESTART_MODE", "").strip().lower() or "task"
        try:
            if mode not in {"task", "supervisor"}:
                raise RuntimeError("TASKHUB_UPDATE_RESTART_MODE 只允许 task 或 supervisor")
            if command["action"] == "prepare":
                target = deploy_local.prepare(config, command["target"])
                self.feedback = {"batch": batch, "report": "prepared", "target": target}
            elif command["action"] == "apply":
                # 一次人工重试会签发新的批次号，重复投递同一次安装则无需重做。
                if batch == self._applied_batch:
                    return
                deploy_local.apply(config, command["target"])
                self._applied_batch = batch
                self.restart_pending = (batch, config, mode)
        except (RuntimeError, ValueError, OSError) as exc:
            self.feedback = {"batch": batch, "error": str(exc)[:512]}
        if self.restart_pending:
            return self._finish_restart()
