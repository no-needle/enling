"""离线迁移单个已安装应用的配置和版本绑定，保留旧目录供旧版本回滚。

仅接受本机管理员指定的旧清单，按旧版覆盖顺序合并。所有客户分别处理，
暂存成功后一次提交，避免应用在迁移中途读到不完整的配置。
"""

import argparse  # 显式指定设备根和旧清单，禁止从任务消息选择来源。
import json  # 从本机安装记录获取应用标识及旧配置顺序。
from pathlib import Path  # 检查路径边界，防止链接指向其他应用。
import re  # 约束客户别名、版本号与旧配置子目录。
from tempfile import TemporaryDirectory  # 在目标卷上暂存，异常时清理未完成的副本。

from dotenv import dotenv_values  # 禁用变量插值，避免混入管理员终端的环境。
from taskhub_core.envload import _app_dir, _bound_base


def _local(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("配置目录和文件不能重定向")
    return path


def _migrate(root, manifest):
    data = json.loads(manifest.read_text("utf8"))
    job = data["app_id"]
    target = _app_dir(root, job, installed=True)
    old = _local(root.resolve() / "config/applications" / job)
    if not old.is_dir() or target.exists() or target.is_symlink():
        raise ValueError("旧配置不存在或目标已有配置，停止迁移")
    parts = list(data.get("env_packages", []))
    if "config/product/.env.example" in data.get("development_files", []):
        parts.append("config/product")
    if any(not re.fullmatch(r"(?:config/)?[A-Za-z0-9_-]+", item) for item in parts):
        raise ValueError("旧清单的配置目录无效")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        stage = Path(folder).resolve() / job
        profiles = _local(old / "profiles")
        for base in [old, *profiles.glob("*")]:
            if base != old and (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", base.name)
                                or not _local(base).is_dir()):
                raise ValueError("客户配置目录无效")
            dest = stage / base.relative_to(old)
            dest.mkdir(parents=True)
            values = {}
            # 每个客户从空字典开始，显式空值也必须覆盖前一层。
            for source in [base, *(base / "config" / part.removeprefix("config/") for part in parts)]:
                file = _local(source / ".env")
                if file.is_file():
                    values.update({k: v for k, v in dotenv_values(
                        file, interpolate=False, encoding="utf-8-sig").items() if v is not None})
            output = dest / ".env"
            with output.open("x", encoding="utf8") as stream:
                for key, value in values.items():
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
                        raise ValueError("旧配置键名无效")
                    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
                    stream.write(f"{key}='{escaped}'\n")
            if dotenv_values(output, interpolate=False) != values:
                raise ValueError("配置写入后校验失败")
        for pointer in _local(old / "bindings").glob("*"):
            _local(pointer)
            _bound_base(old, pointer.name)
            (stage / "bindings").mkdir(exist_ok=True)
            (stage / "bindings" / pointer.name).write_bytes(pointer.read_bytes())
            _bound_base(stage, pointer.name)
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    _migrate(args.root, args.manifest)
    print("迁移完成，旧配置已原样保留。")
