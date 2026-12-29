"""完整 Worker 的独立发行包。按系统目录和文件类型打包，设备上再选择应用与签名插件。"""
import argparse  # 命令行指定发行目录。
from pathlib import Path  # 从脚本自身定位仓库，避免打包用户工作目录。
from tempfile import TemporaryDirectory  # 同盘写入完成后再替换，避免发布半包。
from zipfile import ZIP_DEFLATED, ZipFile  # 标准 ZIP 不依赖开发机环境。

from scripts.release_sources import _host_source

_ROOT = Path(__file__).resolve().parents[1]


def _build(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    files = {"taskhub_core/__init__.py", "taskhub_core/defaults.py", "taskhub_core/envload.py", "taskhub_core/runlog.py",
             "enling_plugins.py", "enling_runtime.py", "scheduler/requirements.txt",
             "deploy/plugin-access.json", "deploy/publisher.pem"}
    # 不遍历仓库根，不复制虚拟环境、配置、会话或本机业务代码。
    # 系统包按同一张路径表展开，开发工具和应用不会进入 Worker。
    for folder in ("scheduler", "taskhub_sdk", "taskhub_runtime", "taskhub_contracts", "taskhub_gateway"):
        files.update(folder + "/" + p.name for p in _host_source(_ROOT, folder).glob("*.py"))
    files.add("taskhub_contracts/__init__.py")
    files.update("taskhub_contracts/workflows/" + p.name
                 for p in _host_source(_ROOT, "taskhub_contracts/workflows").glob("*.json"))
    dest = out / "enling-worker.zip"
    with TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp) / dest.name
        with ZipFile(stage, "w", ZIP_DEFLATED) as bundle:
            # 区分离线发行设备与开发源码，关闭同步也不能关闭发行版验签。
            bundle.writestr("deploy/worker.release", "1")
            for name in sorted(files):
                path = _host_source(_ROOT, name)
                if path.resolve() != path:
                    raise ValueError("发行文件不能使用符号链接")
                bundle.write(path, name)
        stage.replace(dest)
    return dest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="构建恩零完整 Worker，不包含业务插件")
    cli.add_argument("--out", type=Path, default=_ROOT / "dist/modular")
    print(_build(cli.parse_args().out))

