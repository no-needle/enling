"""仅在独立工程内调试，防止错误加载设备上的已安装版本。"""

import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。

from taskhub_sdk.jobfile import JobFileError, load_job_file
from taskhub_sdk.manifest import _identity


def _debug(file):
    """本地调试只在当前可编辑工程执行。任务文件不能指定其他入口或切换已安装版本。"""
    from importlib import import_module, util  # 先核对可编辑安装的位置，再加载本工程入口。

    from taskhub_core.envload import _application_scope
    from taskhub_sdk.registry import register, run_job

    base = Path.cwd().resolve()
    config = json.loads((base / "app.json").read_text(encoding="utf8"))
    job, _ = _identity(config)
    task = load_job_file(file)
    if job != task["job"] or config["entrypoint"] != f"applications.{job}.main:run":
        raise JobFileError("任务名或入口与当前独立工程不一致")
    module = config["entrypoint"].split(":")[0]
    # 验证入口也可能导入上级包，必须先切换到当前工程环境。
    with _application_scope(base, config, base):
        spec = util.find_spec(module)
        if not spec or not spec.origin or Path(spec.origin).resolve() != base / "main.py":
            raise JobFileError("入口未指向当前工程，请在本工程执行 pip install -r requirements.txt")
        register(job, import_module(module).run, replace=True)
        result = run_job(job, task["payload"])
    # 与安装版一致，只输出执行状态。业务详情在断点查看，避免将回执中的凭据打印到终端。
    ok = result.get("ok") is True
    print(json.dumps({"ok": ok}))
    return 0 if ok else 1
