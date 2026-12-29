"""构建和安装共用清单校验，保证两端对名称、资源和试跑策略的约束一致。"""

from .legacy import _signed

from pathlib import Path  # 约束源文件和目标目录。

from .policies import _readiness, _trial
from .runtime import _valid


def _identity(config):
    job, version = config["app_id"], config["version"]
    # 恩零签名插件由设备分发接口安装，独立 ZIP 不得占用它的任务名。
    if not _valid(job, version) or _signed(job) or config["protocol_version"] != 1:
        raise ValueError("应用名、版本或协议不受支持")
    # 同时覆盖构建、导出和安装，非法声明在运行前即被拒绝。
    _trial(config)
    _readiness(config)
    return job, version


def _resource_names(config):
    """仅接受明确声明的静态数据，禁止路径跳转、配置文件和设备会话混入安装包。"""
    names = set()
    for name in config.get("resources", []):
        path = Path(name)
        if (len(path.parts) < 2 or path.as_posix() != name or path.suffix not in {".sql", ".json"}
                or not all(part.isidentifier() for part in path.with_suffix("").parts)
                or path.stem.endswith("_session") or path.name == "app.json"):
            raise ValueError("静态资源路径无效")
        names.add(name)
    return names
