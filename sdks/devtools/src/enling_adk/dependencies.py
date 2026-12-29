"""按开发者声明的直接依赖计算完整锁，独立工程从当前虚拟环境读取已安装的 SDK。"""
import json  # 序列化清单，保留中文业务说明。
import re  # 限制 SDK 名称，避免将用户参数用作任意路径。
from importlib.metadata import distribution  # 独立开发时读取 wheel 的实际版本。
from pathlib import Path  # 从工程清单定位锁文件和开发包目录。

from .wheel import _ROOT, _resolve, _wheel


def _version(name):
    if not re.fullmatch(r"taskhub-[a-z0-9-]+", name):
        raise ValueError("SDK 名称无效")
    if (_ROOT / "sdks/core/sdk.json").is_file():
        return json.loads((_ROOT / "sdks" / name[8:] / "sdk.json").read_text("utf8"))["version"]
    return distribution(name).version


def _locks(direct):
    # 执行协议随应用交付，开发工具只进入 vendor，设备无需安装构建器。
    roots = {"taskhub-runtime": _version("taskhub-runtime"), **direct}
    if "taskhub-devtools" in roots:
        raise ValueError("开发工具不能声明为应用运行依赖")
    items = _resolve(dict(sorted(roots.items())), complete=False)
    pins = {}
    for spec, _ in items.values():
        for pin in spec["dependencies"]:
            key = re.sub(r"[-_.]+", "-", pin.split("==")[0]).lower()
            if pins.setdefault(key, pin) != pin:
                raise ValueError(f"第三方依赖版本冲突 {key}")
    return {name: spec["version"] for name, (spec, _) in items.items()}, list(pins.values())


def _development(config):
    # 先严格核验运行锁，再由固定版本的 ADK 补齐仅构建时需要的签名工具。
    _resolve(config["sdk_lock"])
    return _resolve({**config["sdk_lock"], "taskhub-devtools": config["adk_version"]}, complete=False)


def _sync(path, additions=()):
    """先完整解析并生成 wheel，再同步项目文件。失败时恢复原声明。"""
    path = path.resolve()
    base = path.parent
    config = json.loads(path.read_text("utf8"))
    direct = dict(config.get("sdk", config["sdk_lock"]))
    for value in additions:
        name, _, pin = value.partition("==")
        direct[name] = pin or _version(name)
    lock, pins = _locks(direct)
    config.update(sdk=direct, sdk_lock=lock, dependencies=pins, adk_version=_version("taskhub-devtools"))
    pyproject = base / "pyproject.toml"
    text = pyproject.read_text("utf8")
    line = json.dumps([f"{name}=={version}" for name, version in lock.items()])
    text, count = re.subn(r"(?m)^dependencies = .*", "dependencies = " + line, text)
    if count != 1:
        raise ValueError("项目依赖声明格式不正确")
    text = re.sub(r'(?m)^version = ".*"', lambda _: "version = " + json.dumps(config["version"]), text, count=1)
    for spec, files in _development(config).values():
        _wheel(spec, files, base / "vendor")
    updates = {path: json.dumps(config, ensure_ascii=False, indent=2) + "\n", pyproject: text,
               base / "requirements.lock": "\n".join(pins) + "\n",
               base / "requirements.txt": "--find-links ./vendor\n-r requirements.lock\ntaskhub-devtools==" + config["adk_version"] + "\n-e .\n"}
    original = {file: file.read_bytes() if file.exists() else None for file in updates}
    try:
        for file, content in updates.items():
            file.write_text(content, "utf8")
    except OSError:
        for file, data in original.items():
            if data is not None:
                file.write_bytes(data)
            else:
                file.unlink(missing_ok=True)
        raise
