"""按设备安装名解析系统 SDK 的源码位置，避免扫描应用目录或收集业务配置。"""
from pathlib import Path  # 所有路径均相对调用方指定的仓库根目录。


def _host_source(root, name):
    owner = {"taskhub_core": "core", "taskhub_gateway": "gateway", "taskhub_runtime": "runtime",
             "taskhub_sdk": "runtime", "taskhub_contracts": "contracts",
             "enling_plugins.py": "signed", "enling_runtime.py": "signed"}.get(Path(name).parts[0])
    if Path(name).as_posix() == "taskhub_contracts/__init__.py":
        owner = "job-names"
    return (root / "sdks" / owner / "src" if owner else root) / name
