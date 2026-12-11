"""持久化协调更新批次，维护期间保留队列并等待现有任务自然结束。"""

# json：单批次进度与设备反馈在 SQLite 原子提交。
import json
# os：读取管理员在本机设置的更新入口。
import os
# pathlib：读取构建镜像时落盘的提交标识。
from pathlib import Path
# re：只接受完整的 Git 提交标识。
import re
# time：阶段超时。
import time
# uuid：进程和批次标识。
from uuid import uuid4

from common.taskhub import deploy_local
from . import store, task_logs


def deployment_mode():
    """Docker 交给宿主机执行，Windows 交给本机计划任务。"""
    if len(os.getenv("TASKHUB_UPDATE_DOCKER_KEY", "").strip()) >= 24:
        return "docker"
    if os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip():
        return "windows"
    return "disabled"


def docker_revision():
    """读取在镜像构建时写入的 Git 提交，进程环境不能替换此标识。"""
    try:
        revision = (Path(__file__).resolve().parents[2] / ".build-revision").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""
    return revision if re.fullmatch(r"[0-9a-f]{40}", revision) else ""


def read(conn):
    row = conn.execute("SELECT state_json FROM managed_update WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def save(conn, state):
    conn.execute(
        """INSERT INTO managed_update(id, state_json) VALUES (1, ?)
           ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json""",
        (json.dumps(state, ensure_ascii=False),),
    )
    conn.commit()


def paused(conn):
    return read(conn).get("phase") not in (None, "complete", "aborted")


def running(conn):
    """兼容队列与调度队列的执行中任务都要排空。"""
    rows = [dict(row) for row in conn.execute(
        """SELECT task_id, consumer, leased_until, 'dispatch' AS queue
           FROM dispatch_tasks WHERE status='执行中'
           UNION ALL SELECT task_id, consumer, leased_until, 'product'
           FROM product_tasks WHERE status='执行中'"""
    )]
    now = store._now()
    for row in rows:
        row["lease_expired"] = not row["leased_until"] or row["leased_until"] <= now
    return rows


def confirm_stopped(conn, state, task_id, consumer, queue):
    """只核销管理员确认已停止的旧领取，维护门闩保持关闭。"""
    if state.get("phase") != "drain" and not (
        state.get("phase") == "blocked" and state.get("resume_phase") == "drain"
    ):
        raise ValueError("当前阶段不可核销执行记录")
    table = {"dispatch": "dispatch_tasks", "product": "product_tasks"}[queue]
    now = store._now()
    changed = conn.execute(
        f"""UPDATE {table} SET status='失败', consumer='', leased_until=NULL,
            error='维护排空：管理员确认旧执行已停止，请核验结果后再重跑', updated_at=?
            WHERE task_id=? AND consumer=? AND status='执行中'
            AND (leased_until IS NULL OR leased_until='' OR leased_until<=?)""",
        (now, task_id, consumer, now),
    )
    if not changed.rowcount:
        raise ValueError("执行记录已变化或租约仍有效")
    if queue == "dispatch":
        task_logs.finish_interrupted(conn, task_id, "维护核销")
    conn.commit()


def phase(state, name):
    state.update(phase=name, since=time.time(), error="")


def start(conn, server, workers, *, mode="windows"):
    if paused(conn):
        raise ValueError("已有更新批次处于维护状态")
    state = {
        "batch": uuid4().hex, "server": server, "server_mode": mode,
        "workers": {key: {"config": config, "status": "等待"} for key, config in workers.items()},
    }
    phase(state, "drain")
    save(conn, state)
    return state


def worker_poll(conn, device, body):
    state = read(conn)
    worker = state.get("workers", {}).get(device)
    if not worker or not paused(conn):
        return {}
    worker.update(last_seen=time.time(), reported_version=body.version, reported_boot=body.boot)
    stage = state["phase"]
    if body.batch == state["batch"] and body.error:
        worker.update(status="失败", error=body.error)
    elif stage == "prepare" and body.batch == state["batch"] and body.report == "prepared":
        worker.update(status="已检查", boot=body.boot)
    elif stage in {"workers", "verify"} and worker.get("boot") and body.boot != worker["boot"] and body.version == state["target"]:
        worker.update(status="已更新", error="")
    elif stage == "verify" and body.version and body.version != state["target"]:
        worker.update(status="失败", error="设备运行版本与目标不一致")
    elif stage in {"workers", "verify"} and worker["status"] == "已更新":
        worker.update(status="待核验", error="设备重新上报的运行版本与目标不一致")
    elif stage == "workers" and body.batch == state["batch"] and body.report == "restarting":
        worker["status"] = "重启中"
    save(conn, state)
    command = {
        "prepare": "prepare" if worker["status"] == "等待" else "",
        "workers": "apply" if worker["status"] == "已检查" else "",
    }.get(stage, "")
    if command:
        return {"batch": state["batch"], "action": command,
                "target": state["target"], "config": worker["config"]}
    return {}


def docker_poll(conn, body):
    """向宿主机发出固定动作，只接受当前批次和当前动作的反馈。"""
    state = read(conn)
    command_id = state.get("docker_command_id")
    stage = state.get("phase")
    action = {"server_check": "prepare", "server_restart": "apply"}.get(stage)
    if state.get("server_mode") != "docker" or not command_id or not action:
        return {}
    if stage == "server_restart" and state.get("docker_deployed"):
        return {}

    matches = body.batch == state["batch"] and body.command_id == command_id
    if matches and body.error:
        state["resume_phase"] = "drain" if stage == "server_check" else "workers"
        phase(state, "blocked")
        state["error"] = body.error
        save(conn, state)
        return {}
    if matches and stage == "server_check" and body.report == "prepared":
        if not re.fullmatch(r"[0-9a-f]{40}", body.target) or state.get("target", body.target) != body.target:
            raise ValueError("Docker 宿主机预检返回的提交无效或与批次目标不一致")
        state["target"] = body.target
        phase(state, "prepare")
        save(conn, state)
        return {}
    if matches and stage == "server_restart" and body.report == "deployed":
        if body.target != state["target"]:
            raise ValueError("Docker 宿主机部署回报与批次目标不一致")
        state["docker_deployed"] = True
        save(conn, state)
        return {}
    return {
        "batch": state["batch"],
        "command_id": command_id,
        "action": action,
        "target": state.get("target", ""),
        "version": docker_revision(),
    }


class Coordinator:
    """维护批次，在后台执行 Windows 操作或等待 Docker 宿主机反馈。"""

    def __init__(self):
        self.boot = uuid4().hex
        self.version = docker_revision() if deployment_mode() == "docker" else deploy_local.running_commit()

    def tick(self, db):
        action = None
        with db.lock:
            state = read(db.conn)
            current = state.get("phase")
            docker = state.get("server_mode") == "docker"
            if current == "drain" and not running(db.conn):
                phase(state, "server_check")
                if docker:
                    state["docker_command_id"] = uuid4().hex
                else:
                    action = "prepare"
            elif current == "server_check" and not docker and state.get("server_boot") != self.boot:
                action = "prepare"
            elif current == "prepare" and all(w["status"] == "已检查" for w in state["workers"].values()):
                phase(state, "workers")
            elif current == "workers" and all(
                w["status"] == "已更新" and time.time() - w["last_seen"] < 60
                for w in state["workers"].values()
            ):
                if state.get("server_boot") == self.boot and self.version == state["target"] and state.get("server_restarted"):
                    phase(state, "verify")
                else:
                    phase(state, "server_restart")
                    if docker:
                        state.update(docker_command_id=uuid4().hex, docker_deployed=False, server_boot=self.boot)
                    else:
                        action = "restart"
            elif current == "server_restart" and (
                state.get("docker_deployed") if docker else state.get("server_boot") != self.boot
            ):
                # 由宿主机确认两个服务就绪，再由新进程核验自己的镜像版本。
                if self.version == state["target"] and state.get("server_boot") != self.boot:
                    phase(state, "verify")
                    state.update(server_restarted=True, server_boot=self.boot)
                    for item in state["workers"].values():
                        item["status"] = "待核验"
                else:
                    phase(state, "blocked")
                    state["resume_phase"] = "workers"
                    state["error"] = "重启后的 Server 版本与目标不一致"
            elif current == "verify" and all(
                w["status"] == "已更新" and time.time() - w["last_seen"] < 60
                for w in state["workers"].values()
            ):
                phase(state, "complete")
            elif current in {"drain", "prepare", "workers", "server_restart", "verify"} or (
                docker and current == "server_check"
            ):
                failures = [key for key, w in state["workers"].items() if w["status"] == "失败"]
                timeout = 1800 if docker and current in {"server_check", "server_restart"} else 600
                if not failures and time.time() - state["since"] < timeout:
                    return
                state["resume_phase"] = "drain" if current == "server_check" else current
                phase(state, "blocked")
                state["error"] = ("设备更新失败：" + "、".join(failures)) if failures else "阶段等待超时，请查看在跑任务和设备状态"
            else:
                return
            if action:
                state["server_boot"] = self.boot
            save(db.conn, state)

        try:
            if action == "prepare":
                target = deploy_local.prepare(state["server"], state.get("target"))
                with db.lock:
                    state["target"] = target
                    phase(state, "prepare")
                    save(db.conn, state)
            elif action == "restart":
                deploy_local.apply(state["server"], state["target"])
                deploy_local.restart(state["server"])
        except (ValueError, OSError, RuntimeError) as exc:
            with db.lock:
                latest = read(db.conn)
                if latest.get("batch") == state["batch"]:
                    latest["resume_phase"] = "drain" if action == "prepare" else "workers"
                    phase(latest, "blocked")
                    latest["error"] = str(exc)
                    save(db.conn, latest)
