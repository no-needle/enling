"""独立包子进程入口。健康检查只加载模块，执行任务时才读取外部配置和租约。"""

from importlib import import_module  # 仅导入安装包声明的入口及自检依赖。
import json  # 解析标准输入中的任务，回执只允许 JSON 数据。
import os  # 按设备上的持久化目录查找会话文件。
from pathlib import Path  # 定位本次运行专用的结果文件。
import sqlite3  # 设备日志库不可用时继续保留文件日志。
import sys  # 从管道读取参数，避免凭据出现在命令行。
from types import SimpleNamespace  # 只传递暂存库路径，避免导入 Worker 的后台线程。
from contextlib import ExitStack  # 在入口导入前准备配置，异常时同样退出作用域。

from taskhub_core.envload import _application_scope, _app_dir, _bound_base
from taskhub_core.runlog import get_logger
from taskhub_gateway import TaskHubClient
from taskhub_sdk.task_log import TaskLogHandler
from taskhub_gateway.lease import LeaseLost, activate_lease
from taskhub_sdk.registry import register, run_job


def _main():
    with ExitStack() as stack:
        _invoke(stack)


def _invoke(stack):
    manifest = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("app.json")
    config = json.loads(manifest.read_text(encoding="utf-8"))
    job = config["app_id"]
    if sys.argv[1] == "--check":
        # 自检不读取设备或业务配置，即使被检查的旧模块再次调用加载器也保持空配置。
        stack.enter_context(_application_scope(manifest.resolve().parent, {"app_id": job}, manifest.resolve().parent))
        for module in config.get("checks", []):
            import_module(module)
    else:
        request = json.load(sys.stdin.buffer)
        root = Path(request["root"])
        # 目录只由本地启动模式和经过校验的应用身份决定，调度请求不能指定凭据文件。
        base = manifest.resolve().parent if len(sys.argv) > 2 else _bound_base(
            _app_dir(root, job, installed=True), config["version"])
        stack.enter_context(_application_scope(base, config, root))
        os.environ["APP_LOG_DIR"] = str(root / (os.getenv("APP_LOG_DIR") or "logs"))
        os.chdir(root)
        lease = request.get("lease")
        if lease:
            if request.get("log_path"):
                try:
                    spool = SimpleNamespace(path=request["log_path"])
                    get_logger().addHandler(TaskLogHandler(spool, lease["run_id"]))
                except sqlite3.Error:
                    get_logger().warning("任务日志暂存不可用，继续写本地日志")
            hub = TaskHubClient(base_url=lease["base_url"], token=lease["token"])

            def check():
                # 在每次业务写入前仍需同步核对租约，不能只依靠父进程的周期续租。
                response = hub.renew_dispatch_lease(lease["task_id"], lease["run_id"])
                if not response or not response.get("renewed"):
                    raise LeaseLost("租约已失效")

            activate_lease({"renew": check})
    module, symbol = config["entrypoint"].split(":")
    fn = getattr(import_module(module), symbol)
    if not callable(fn):
        raise TypeError("应用入口不可调用")
    if sys.argv[1] != "--check":
        register(job, fn, replace=True)
        result = run_job(job, request["payload"])
        Path(sys.argv[1]).write_text(json.dumps(result, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    _main()
