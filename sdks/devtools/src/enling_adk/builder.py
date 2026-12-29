"""生成可安装应用，签名包继续委托原有构建器。"""

import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。
import tempfile  # 同目录生成临时版本指针，避免并发读取半份文件。
import zipfile  # 用标准 ZIP 传输源码，禁止打包凭据和本地状态。

from .wheel import _commit_artifact
from taskhub_sdk.manifest import _identity
from .validator import _check, _runtime_sources, _project_metadata

def _build(path, output):
    # 旧签名应用沿用原构建器，不能按普通 ZIP 打包，否则设备无法校验授权和组件版本。
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("delivery") == "signed" or (path.name == "manifest.json" and "app_id" not in config and "id" in config):
        from taskhub_sdk.registry import _plugins
        plugins = _plugins()
        if plugins is None:
            raise ValueError("请在含签名应用构建工具的开发环境中打包")
        return plugins.build(path.parent, output)
    job, version = _identity(config)
    sources = _runtime_sources(config)
    if "project_sources" in config:
        # 应用源码相对清单定位，不能从已安装包或原始仓库取旧版本。
        base = path.resolve().parent
        _project_metadata(base, config)
        for name in config["project_sources"]:
            file = (base / name).resolve()
            relative = file.relative_to(base)
            if file.suffix != ".py" or not file.is_file():
                raise ValueError(f"无效应用源码 {name}")
            sources[f"applications/{job}/{relative.as_posix()}"] = file
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{job}-{version}.zip"
    # 先审计临时归档，再原子替换正式文件，失败时保留上次可用版本。
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        draft = Path(tmp) / archive.name
        with zipfile.ZipFile(draft, "w", zipfile.ZIP_DEFLATED) as bundle:
            # 固定 ZIP 时间戳，同一份源码单独构建和随套件构建时能复用已安装版本。
            for name, data in [("app.json", path.read_bytes()), *(
                (name, file.read_bytes()) for name, file in sorted(sources.items())
            )]:
                bundle.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(draft) as bundle:
            _check(bundle, job)
        _commit_artifact(draft, archive)
    return archive
