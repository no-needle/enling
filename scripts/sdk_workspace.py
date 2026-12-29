"""PEP 660 可编辑开发。安装路径清单不执行启动脚本，卸载时由 pip 清理。"""
from pathlib import Path  # 源码目录由当前构建后端定位，不依赖启动目录。
from tempfile import TemporaryDirectory  # 只在临时目录创建路径文件。
from importlib.util import spec_from_file_location, module_from_spec  # 首次安装尚未注册 SDK 路径，直接复用标准 wheel 构建器。


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    root = Path(__file__).resolve().parents[1]
    paths = [str(path) for path in sorted((root / "sdks").glob("*/src")) if path.is_dir()]
    spec = spec_from_file_location("_workspace_wheel", root / "sdks/devtools/src/enling_adk/wheel.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    metadata = {"name": "enling-workspace", "version": "2.0.0", "requires": {}, "dependencies": []}
    with TemporaryDirectory() as tmp:
        file = Path(tmp) / "enling_workspace.pth"
        file.write_text("\n".join(paths) + "\n", "utf8")
        return module._wheel(metadata, {file.name: file}, Path(wheel_directory)).name
