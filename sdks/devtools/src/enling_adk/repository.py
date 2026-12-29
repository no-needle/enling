"""内部文件发行库。以共享目录或本地磁盘保存不可变版本，最后提交发布记录。"""
import hashlib  # 对完整制品计算摘要，读取时校验文件是否完整。
import json  # 记录应用或 SDK 直接依赖及各文件摘要，不保存开发机路径。
from pathlib import Path  # 发布记录只允许引用本版本目录下的普通文件。
import tempfile  # 在发行目录同盘完成构建，避免读到写入一半的归档。

from .builder import _build
from .wheel import _resolve, _wheel, _commit_artifact


def _publish(manifest, repository):
    """同名同版本只允许幂等重发。离线库由企业自行限制目录的写入权限。"""
    config = json.loads(manifest.read_text("utf8"))
    repository.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=repository) as tmp:
        stage = Path(tmp)
        if manifest.name == "sdk.json":
            name = config["name"]
            items = _resolve({name: config["version"]}, complete=False)
            if items[name][0] != config:
                raise ValueError("SDK 声明与构建环境不一致")
            # 每个依赖单独登记，历史 SDK 可以直接通过 pip --find-links 安装。
            for spec, files in items.values():
                wheel = _wheel(spec, files, stage)
                record = _record(repository, "sdks", spec["name"], spec["version"], spec["requires"], wheel)
            return record
        archive = _build(manifest, stage)
        if config.get("delivery") == "signed":
            # 单独保存待签名制品，防止被设备当作普通源码包直接激活。
            steps = {item["id"]: item["version"] for item in config.get("steps", [])}
            return _record(repository, "signed", config["app_id"], config["version"], steps, archive)
        return _record(repository, "applications", config["app_id"], config["version"], config["sdk_lock"], archive)


def _record(repository, kind, name, version, dependencies, artifact):
    directory = repository / kind
    directory.mkdir(exist_ok=True)
    meta = {"type": kind, "name": name, "version": version, "dependencies": dependencies,
            "filename": artifact.name, "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}
    draft = artifact.with_suffix(".json")
    draft.write_bytes(json.dumps(meta, sort_keys=True, indent=2).encode())
    _commit_artifact(artifact, directory / artifact.name)
    record = directory / draft.name
    _commit_artifact(draft, record)
    return record


def _history(repository):
    for record in sorted(repository.glob("*/*.json")):
        if record.parent.name not in {"sdks", "applications", "signed"}:
            continue
        item = json.loads(record.read_text("utf8"))
        file = record.with_suffix({"sdks": ".whl", "applications": ".zip", "signed": ".enplugin"}[record.parent.name])
        if file.name != item["filename"] or file.is_symlink() or hashlib.sha256(file.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError(f"发行文件校验失败 {record.name}")
        yield item
