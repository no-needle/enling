"""组装普通或去重套件，保留每个成员的原始摘要。"""

import hashlib  # 计算套件成员摘要，用于还原后校验。
import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。

from .wheel import _ROOT

import tempfile  # 同目录生成临时版本指针，避免并发读取半份文件。
import zipfile  # 用标准 ZIP 传输源码，禁止打包凭据和本地状态。

from .wheel import _commit_artifact
from taskhub_sdk.manifest import _identity
from taskhub_sdk.runtime import _valid
from .builder import _build

def _pack_member(bundle, archive, index, written):
    """沿 ZIP 本地文件头边界切分，复用相同的压缩块并保留原中央目录。

    直接拼回原字节可以跨压缩库版本复现独立包摘要，避免重复安装误报版本冲突。
    """
    data = archive.read_bytes()
    with zipfile.ZipFile(archive) as member:
        offsets = [entry.header_offset for entry in member.infolist()] + [member.start_dir, len(data)]
    parts = []
    for start, stop in zip(offsets, offsets[1:]):
        block = data[start:stop]
        digest = hashlib.sha256(block).hexdigest()
        if digest not in written:
            bundle.writestr(zipfile.ZipInfo("objects/" + digest), block)
            written.add(digest)
        parts.append(digest)
    index[archive.name] = {"parts": parts, "sha256": hashlib.sha256(data).hexdigest()}


def _bundle(manifest, output, *, compact=False):
    """套件只负责一起分发，节点执行关系仍由网关管理。"""
    config = json.loads(manifest.read_text(encoding="utf-8"))
    name, version = _identity(config)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        archives = []
        for job, expected in config["apps"].items():
            if not _valid(job, expected):
                raise ValueError("套件引用无效")
            source = _ROOT / "applications" / job / "app.json"
            archive = _build(source, Path(tmp))
            if archive.name != f"{job}-{expected}.zip":
                raise ValueError(f"套件锁定版本与源码不符 {job}")
            archives.append(archive)
        path = output / f"{name}-{version}.zip"
        draft = Path(tmp) / "bundle.tmp"
        with zipfile.ZipFile(draft, "w") as bundle:
            if compact:
                index, written = {}, set()
                for archive in archives:
                    _pack_member(bundle, archive, index, written)
                bundle.writestr(zipfile.ZipInfo("compact.json"), json.dumps({"manifest": config, "members": index}))
            else:
                bundle.writestr(zipfile.ZipInfo("bundle.json"), manifest.read_bytes())
                for archive in archives:
                    bundle.writestr(zipfile.ZipInfo(archive.name), archive.read_bytes())
        _commit_artifact(draft, path)
        print(path)
