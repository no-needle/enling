"""恩零轻量执行器入口。发布时与白名单模块放在同一目录，不导入完整业务注册表。

专用领单接口只返回设备已安装的插件。插件在独立解释器运行，空闲时才同步版本。
"""
# logging 记录运行阶段，避免把任务参数、请求头或服务端错误正文输出到终端。
import logging
# os 读取安装向导保存的企业配置。
import os
# pathlib 固定工作目录，避免从用户当前目录误读配置或公钥。
from pathlib import Path
# time 负责心跳节流和网关暂时不可用时的退避。
import time
# urllib.parse 检查地址，企业密钥只发送给配置的 HTTPS 根站。
from urllib.parse import urlsplit

# dotenv 从安装目录载入配置，requests 为所有调用禁用跨站跳转。
from dotenv import load_dotenv
import requests

# 打包脚本原样复制现有 HTTP 客户端、租约控制、同步代理和签名运行库。
from gateway import TaskHubClient, TaskHubError
from lease import LeaseKeeper
from plugin_agent import PluginAgent
import enling_plugins as pkg

VERSION = "1.1.1"
ROOT = Path(__file__).resolve().parent


class _Gateway(TaskHubClient):
    """复用网关的心跳、续租、回执及重试协议，只为专用领单添加设备认证。"""

    def _call(self, method, path, *, params=None, body=None, timeout=None):
        headers = {"X-Auth-Token": self.token}
        if path == "/dispatch/plugins/next":
            headers["X-Update-Key"] = os.environ["TASKHUB_UPDATE_WORKER_KEY"]
        try:
            with requests.request(method, self.base_url + path, headers=headers, params=params,
                                  json=body, timeout=timeout or 15, allow_redirects=False) as response:
                if response.status_code == 204:
                    return None
                if response.status_code != 200:
                    raise TaskHubError(f"网关 HTTP {response.status_code}")
                return response.json()
        except requests.RequestException as exc:
            raise TaskHubError("连不上网关") from exc


def _run(hub, task):
    # 不将同步状态推断成成功。开始前重新核对租约，旧批次不得执行或触发下游。
    tid, run = task["task_id"], task["run_id"]
    job = pkg.check(task["job"], pkg.NAME)

    def renew():
        try:
            return bool((hub.renew_dispatch_lease(tid, run) or {}).get("renewed"))
        except TaskHubError:
            logging.warning("续租失败，等待网关核对本轮状态")
            return False

    if not renew():
        return
    logging.info("开始执行 %s", job)
    with LeaseKeeper(renew, interval_sec=10):
        try:
            result = pkg.execute(job, task["payload"])
            ok = result["ok"]
        except Exception as exc:
            logging.error("插件异常 %s", type(exc).__name__)
            result, ok = {}, False
    # 成功与失败均按原 run_id 回报。网络超时时只重试回执，不在本机再次执行。
    hub.ack_dispatch_task(task, ok=ok, result=result, error="" if ok else "插件执行失败，请检查参数和运行环境")
    logging.info("已回报 %s", "成功" if ok else "失败")
    return ok


def _main(stop=None, report=None, idle=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    load_dotenv(ROOT / ".env", override=True)
    device = os.getenv("DEVICE_ID", "").strip()
    addr = urlsplit(os.getenv("TASKHUB_BASE_URL", ""))
    if (not device or not os.getenv("TASKHUB_TOKEN") or addr.scheme != "https" or not addr.hostname
            or addr.username is not None or addr.path.strip("/") or addr.query or addr.fragment
            or len(os.getenv("TASKHUB_UPDATE_WORKER_KEY", "")) < 24):
        raise SystemExit("请先运行 Install-Enling.cmd 完成企业配置")
    # 轻量发行版强制使用随包公钥，不能因环境变量缺失退回未签名模式。
    public = ROOT / "deploy" / "publisher.pem"
    if not public.is_file():
        raise SystemExit("缺少发布公钥，请重新解压官方安装包")
    os.environ["ENLING_PLUGIN_PUBLIC_KEY"] = str(public)
    os.environ["ENLING_PLUGIN_HOME"] = str(ROOT / "installed")
    hub = _Gateway()
    agent = PluginAgent(hub, device)
    if not agent.enabled:
        raise SystemExit("请在配置文件中启用 ENLING_PLUGIN_SYNC=1")
    logging.info("恩零轻量执行器 v%s 已启动", VERSION)
    def heartbeat():
        # 安装依赖和执行任务都可能耗时数分钟，后台持续上报主机和执行服务两类在线状态。
        try:
            hub.heartbeat_device(device, meta={"source": "lite"})
            hub.heartbeat_rpa(device, meta={"executor": "lite", "version": VERSION})
        except TaskHubError:
            logging.warning("设备心跳未送达，稍后重试")

    heartbeat()
    with LeaseKeeper(heartbeat, interval_sec=20):
        # 收到停止请求后不再领取新任务，已领取的任务仍完成执行与回报。
        while stop is None or not stop.is_set():
            try:
                if idle and idle(hub, device):
                    return
                if report:
                    report("同步应用" if time.monotonic() >= agent.next_check else "等待任务")
                agent.poll()
                if stop is not None and stop.is_set():
                    break
                task = hub._call("GET", "/dispatch/plugins/next", params={"device": device, "timeout": 10}, timeout=25)
                if task:
                    if report:
                        report("执行中", task["job"])
                    outcome = _run(hub, task)
                    # 未通过初次续租的任务没有执行，不计入本次桌面会话的成功或失败。
                    if report and outcome is not None:
                        report("成功" if outcome else "失败")
                if report:
                    report("等待任务")
            except TaskHubError as exc:
                logging.warning("网关暂不可用 %s，10 秒后重试", str(exc)[:24])
                if report:
                    report("连接重试")
                if stop is None:
                    time.sleep(10)
                else:
                    stop.wait(10)


if __name__ == "__main__":
    _main()
