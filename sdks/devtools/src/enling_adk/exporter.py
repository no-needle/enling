"""只导出清单内的开发文件，附带版本锁定的 SDK。"""

import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。
import shutil  # 把锁定版本的 wheel 复制到独立开发工程。
import tempfile  # 同目录生成临时版本指针，避免并发读取半份文件。
import zipfile  # 用标准 ZIP 传输源码，禁止打包凭据和本地状态。

from .wheel import _commit_artifact
from taskhub_sdk.manifest import _identity
from .builder import _build
from .wheel import _wheel
from .dependencies import _development

def _export(path, output):
    """为独立开发者导出源码和运行库 wheel。只有显式声明的文件可以离开仓库。"""
    config = json.loads(path.read_text(encoding="utf-8"))
    job, version = _identity(config)
    base = path.resolve().parent
    # 开发包和执行包共享真实构建审计，防止导出一个引用其他应用的工程。
    with tempfile.TemporaryDirectory() as preview:
        _build(path, Path(preview))
    output.mkdir(parents=True, exist_ok=True)
    vendor = base / "vendor"
    vendor.mkdir(exist_ok=True)
    archive = output / f"{job}-{version}-dev.zip"
    # 先在临时目录写完整开发包，某个 SDK 校验失败时不覆盖上一次成功导出。
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        draft = Path(tmp) / archive.name
        _write_project(draft, job, base, config, vendor, output)
        _commit_artifact(draft, archive)
    print(archive)


def _write_project(archive, job, base, config, vendor, output):
    """只导出清单列出的开发文件与锁定的 SDK。"""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for spec, files in _development(config).values():
            wheel = _wheel(spec, files, output / "sdks")
            with tempfile.TemporaryDirectory(dir=vendor) as stage:
                copy = Path(stage) / wheel.name
                shutil.copyfile(wheel, copy)
                _commit_artifact(copy, vendor / wheel.name)
            bundle.writestr(zipfile.ZipInfo(f"{job}/vendor/{wheel.name}"), wheel.read_bytes())
        for name in ["app.json", "pyproject.toml", "requirements.lock", "requirements.txt",
                     "README.md", ".env.example", ".gitignore", *config["project_sources"],
                     *config["development_files"]]:
            file = (base / name).resolve()
            relative = file.relative_to(base)
            if (file.name == ".env" or file.suffix not in {".py", ".example", ".json", ".toml",
                    ".lock", ".txt", ".md"} and file.name != ".gitignore"):
                raise ValueError("不支持的开发包文件")
            bundle.writestr(zipfile.ZipInfo(f"{job}/{relative.as_posix()}"), file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
