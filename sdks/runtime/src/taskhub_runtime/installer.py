"""管理可信本地包的安装与版本切换。套件全部自检通过才提交激活事务。"""

import hashlib  # 比对已安装包的摘要，防止同一版本被不同内容覆盖。
import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。
import shutil  # 清理本次安装失败的新目录，保留已有版本。
import subprocess  # 只用目标环境的解释器安装依赖并自检。
import tempfile  # 同目录生成临时版本指针，避免并发读取半份文件。
import venv  # 每个版本使用独立的第三方库目录。
import zipfile  # 用标准 ZIP 传输源码，禁止打包凭据和本地状态。

from taskhub_core.envload import _system_env
from taskhub_sdk.manifest import _identity, _resource_names
from .versions import _python, _valid, app_home


def _activate(job, version):
    _activate_group([(job, version)])


def _activate_group(staged):
    # 所有入口先自检，再一次提交。即使写到第二行时断电，读取方也只会看到完整版本组。
    import sqlite3  # SQLite 负责多安装进程互斥和崩溃回滚。
    from contextlib import closing  # 显式关闭连接，避免设备升级时占用文件。
    from .versions import _release

    for job, version in staged:
        try:
            if not _release(job, {job: version}):
                raise ValueError("无效的应用标识")
        except RuntimeError as exc:
            raise ValueError("指定版本未安装或自检未通过") from exc
    with closing(sqlite3.connect(app_home() / "activation.sqlite")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS active(job TEXT PRIMARY KEY, version TEXT NOT NULL)")
        conn.executemany("INSERT OR REPLACE INTO active VALUES (?, ?)", staged)


def _stage(path, *, wheelhouse=None):
    # 同一份应用可能被多个套件复用。摘要只识别文件内容，不能证明来源可信。
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with zipfile.ZipFile(path) as bundle:
        config = json.loads(bundle.read("app.json"))
        job, version = _identity(config)
        target = app_home() / job / version
        if (target / "ready").is_file():
            if (target / "ready").read_text(encoding="ascii") != digest or not _python(target).is_file():
                raise ValueError(f"{job} 的版本已存在且内容不同或损坏，请检查并升级版本号")
            return job, version
        # 虚拟环境脚本含绝对路径，因此直接创建最终目录，不移动已安装环境。
        target.mkdir(parents=True, exist_ok=False)
        try:
            resources = _resource_names(config)
            if not resources.issubset(bundle.namelist()):
                raise ValueError("安装包缺少静态资源")
            for name in bundle.namelist():
                source = name.endswith(".py") and all(
                    part.isidentifier() for part in name.removesuffix(".py").split("/")
                )
                if name != "app.json" and not source and name not in resources:
                    raise ValueError("安装包包含非法路径")
                bundle.extract(name, target)
            venv.EnvBuilder(with_pip=True).create(target / ".venv")
            python = str(_python(target))
            # 本地 wheelhouse 可离线安装。只传系统路径，安装脚本和自检均看不到设备凭据。
            offline = wheelhouse or path.parent / "wheelhouse"
            flags = ["--no-index", "--find-links", str(offline.resolve())] if offline.is_dir() else []
            subprocess.run([python, "-Es", "-m", "pip", "install", "--disable-pip-version-check", *flags,
                            "--", "python-dotenv>=1.0", *config["dependencies"]], check=True, env=_system_env(), cwd=target.parent)
            subprocess.run([python, "-Es", "-m", "taskhub_sdk.runner", "--check"], cwd=target, check=True, env=_system_env())
            (target / "ready").write_text(digest, encoding="ascii")
        except BaseException:
            # 仅清理本次独占创建的版本，失败不改变当前指针。
            shutil.rmtree(target)
            raise
    return job, version


def _restore_member(bundle, archive, info):
    """只还原清单指定的应用，在创建虚拟环境之前核对整个子包摘要。"""
    digest = hashlib.sha256()
    with archive.open("xb") as stream:
        for key in info["parts"]:
            block = bundle.read("objects/" + key)
            if hashlib.sha256(block).hexdigest() != key:
                raise ValueError("套件数据块校验失败")
            stream.write(block)
            digest.update(block)
    if digest.hexdigest() != info["sha256"]:
        raise ValueError("套件子包摘要不匹配")


def _install(path):
    """套件先安装并检查所有成员，再逐一切换指针，依赖安装失败时旧版本仍可用。"""
    with zipfile.ZipFile(path) as bundle, tempfile.TemporaryDirectory() as tmp:
        compact = json.loads(bundle.read("compact.json")) if "compact.json" in bundle.namelist() else None
        if compact is None and "bundle.json" not in bundle.namelist():
            staged = [_stage(path)]
        else:
            config = compact["manifest"] if compact is not None else json.loads(bundle.read("bundle.json"))
            _identity(config)
            staged = []
            for job, version in config["apps"].items():
                if not _valid(job, version):
                    raise ValueError("套件引用无效")
                archive = Path(tmp) / f"{job}-{version}.zip"
                if compact is None:
                    bundle.extract(archive.name, tmp)
                else:
                    _restore_member(bundle, archive, compact["members"][archive.name])
                offline = path.parent / "wheelhouse"
                staged_item = _stage(archive, wheelhouse=offline) if offline.is_dir() else _stage(archive)
                if staged_item != (job, version):
                    raise ValueError("子包身份与套件声明不符")
                staged.append((job, version))
        _activate_group(staged)
