"""按锁定版本解析内部 SDK，生成纯 Python wheel，开发环境和 Worker 使用同一份文件清单。

只支持仓库内的固定模块名和静态资源。使用标准 wheel 的 RECORD 登记每个文件，
避免递归扫描包目录时混入同命名空间的其他 SDK、缓存或本机配置。
"""

import base64  # wheel 规范要求摘要采用不带填充的 URL 安全编码。
import hashlib  # 计算每个归档成员的 SHA256，供安装工具核验。
from importlib.metadata import distribution  # 独立开发环境从已安装的发行包读取清单。
import json  # 将相同的清单嵌入 wheel，独立工程无需原仓库。
from pathlib import Path, WindowsPath  # 限制每个源文件位于发行包根目录内。


def _workspace_root():
    """开发目录比安装目录多 sdks、工程名和 src 三层，设备使用平铺布局。"""
    base = Path(__file__).resolve().parents[1]
    return base.parents[2] if base.parts[-3:] == ("sdks", "devtools", "src") else base

import re  # 仅接受内部发行名和三段式版本，防止将任意路径作为包名。
import tempfile  # 在输出目录暂存完整 wheel，避免并行导出读到半成品。
import zipfile  # 以固定时间戳写入标准纯 Python wheel。

_ROOT = _workspace_root()


def _resolve(lock, *, complete=True):
    """递归解析依赖，拒绝循环、缺失锁项和同名文件，防止加载顺序改变执行结果。"""
    result, visiting, owners = {}, set(), set()
    workspace = (_ROOT / "sdks/core/sdk.json").is_file()

    def visit(name, version):
        if not re.fullmatch(r"taskhub-[a-z0-9-]+", name) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError("SDK 名称或版本不合法")
        if name in visiting:
            raise ValueError(f"SDK 循环依赖 {name}")
        if name in result:
            if result[name][0]["version"] != version:
                raise ValueError(f"SDK 版本冲突 {name}")
            return
        visiting.add(name)
        if workspace:
            spec = json.loads((_ROOT / "sdks" / name.removeprefix("taskhub-") / "sdk.json").read_text("utf8"))
            root = _ROOT
        else:
            installed = distribution(name)
            if installed.version != version:
                raise ValueError(f"已安装 SDK 版本错误 {name}")
            spec = json.loads(installed.read_text("sdk.json"))
            root = Path(installed.locate_file("")).resolve()
        if (spec["name"], spec["version"]) != (name, version):
            raise ValueError(f"SDK 与锁定版本不符 {name}")
        # wheel 元数据按键排序，源码同样按名称遍历，避免不同遍历顺序生成不同的依赖锁。
        for dep, pin in sorted(spec["requires"].items()):
            visit(dep, pin)
        files = {}
        for key in spec["files"]:
            # 每个清单只读取自己 src 下的文件。独立环境按 wheel 的实际安装位置读取。
            source = root / "sdks" / name[8:] / "src" if workspace else root
            path = source / key
            # 签名模块是现有的单文件入口，仅开发工具可携带，不能开放任意顶层文件。
            signer = name == "taskhub-signed" and key in {"enling_runtime.py", "enling_plugins.py"}
            if (not signer and not re.fullmatch(r"(?:[a-zA-Z_][a-zA-Z_0-9]*/)+[a-zA-Z_][a-zA-Z_0-9]*\.(py|sql|json)", key)
                    or path.resolve() != path or not path.is_file() or key in owners):
                raise ValueError(f"SDK 文件无效或归属重复 {key}")
            owners.add(key)
            files[key] = path
        result[name] = spec, files
        visiting.remove(name)

    for name, version in lock.items():
        visit(name, version)
    if complete and ("taskhub-core" not in lock or result.keys() != lock.keys()):
        raise ValueError("应用没有锁定全部 SDK 依赖")
    return result


def _wheel(spec, files, output):
    """固定的 ASCII 文件名不含逗号，因此 RECORD 可以直接逐行写入三列。"""
    name, version = spec["name"], spec["version"]
    stem = name.replace("-", "_") + "-" + version
    info = stem + ".dist-info/"
    deps = [f"{k}=={v}" for k, v in spec["requires"].items()] + spec["dependencies"]
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nRequires-Python: >=3.11\n"
    metadata += "".join(f"Requires-Dist: {dep}\n" for dep in deps)
    data = {key: file.read_bytes() for key, file in files.items()}
    data[info + "METADATA"] = metadata.encode()
    data[info + "WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    data[info + "sdk.json"] = json.dumps(spec, sort_keys=True).encode()
    records = []
    for key, raw in data.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()
        records.append(f"{key},sha256={digest},{len(raw)}\n")
    data[info + "RECORD"] = ("".join(records) + info + "RECORD,,\n").encode()
    output.mkdir(parents=True, exist_ok=True)
    target = output / (stem + "-py3-none-any.whl")
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        file = Path(tmp) / target.name
        with zipfile.ZipFile(file, "w") as archive:
            for key, raw in data.items():
                archive.writestr(zipfile.ZipInfo(key), raw, compress_type=zipfile.ZIP_DEFLATED)
        _commit_artifact(file, target, f"SDK 内容已变更，请升级版本 {name}")
    return target


def _commit_artifact(file, target, message="同版本内容已变更，请升级版本"):
    """同一目录中原子创建，不允许并发构建覆盖已发布版本。"""
    try:
        # Windows 重命名时拒绝覆盖，其他系统用同盘硬链接实现相同语义。
        if isinstance(target, WindowsPath):
            file.rename(target)
        else:
            target.hardlink_to(file)
    except OSError:
        if target.is_symlink() or not target.is_file():
            raise
        if file.read_bytes() != target.read_bytes():
            raise ValueError(message) from None
