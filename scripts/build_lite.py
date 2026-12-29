"""把轻量执行器及配置向导按白名单打成 Windows 发行包，避免递归收集源码和本机凭据。"""
# argparse 接收可选的输出目录，便于发布到官网挂载目录或临时测试目录。
import argparse
# re 从执行器常量提取发布版本，避免手工维护两套版本号。
import re
# pathlib 以脚本所在仓库为锚点，避免工作目录变化时打错文件。
from pathlib import Path
# zipfile 按目标路径写文件，使安装包不依赖原仓库的包初始化逻辑。
from zipfile import ZipFile, ZIP_DEFLATED
# tempfile 在同一磁盘生成完整包后再替换，防止用户下载到半份文件。
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "scripts/lite_boot.py": "launch.py",
    "scripts/lite_desktop.py": "desktop.py",
    "scripts/lite_executor.py": "executor.py",
    "sdks/gateway/src/taskhub_gateway/client.py": "gateway.py",
    "sdks/gateway/src/taskhub_gateway/lease.py": "lease.py",
    "scheduler/plugin_agent.py": "plugin_agent.py",
    # 签名运行库迁入 SDK 源目录，独立执行器仍按原文件名导入。
    "sdks/signed/src/enling_runtime.py": "enling_runtime.py",
    "sdks/signed/src/enling_plugins.py": "enling_plugins.py",
    "scripts/configure_worker.py": "scripts/configure_worker.py",
    "deploy/plugin-access.json": "deploy/plugin-access.json",
    "deploy/publisher.pem": "deploy/publisher.pem",
    "docs/轻量执行器.md": "使用说明.md",
}


def _build(out):
    out.mkdir(parents=True, exist_ok=True)
    target = out / "enling-lite.zip"
    with TemporaryDirectory(dir=out) as folder:
        stage = Path(folder) / target.name
        with ZipFile(stage, "w", compression=ZIP_DEFLATED) as archive:
            for source, name in FILES.items():
                archive.write(ROOT / source, name)
            archive.writestr("scripts/__init__.py", "")
            version = re.search(r'^VERSION = "([0-9.]+)"', (ROOT / "scripts/lite_executor.py").read_text(encoding="utf8"), re.M)
            archive.writestr("executor.version", version.group(1))
            # 复用完整版的 Python 引导逻辑，轻量版在桌面窗口中绑定，命令行不接触凭据。
            installer = (ROOT / "deploy/windows/Install-Enling.cmd").read_text(encoding="utf8")
            # 轻量发行包不使用源码工作区，不能误装上级目录中的工程。
            installer = "\n".join(line for line in installer.splitlines() if "pyproject.toml" not in line) + "\n"
            command = r'".venv\Scripts\python.exe" -m scripts.configure_worker'
            if command not in installer:
                raise ValueError("安装器入口已变更，请核对轻量版安装流程")
            installer = installer.replace(command, r'".venv\Scripts\python.exe" -m pip download --only-binary=:all: --no-deps Pillow==12.2.0 openpyxl==3.1.5 et_xmlfile==2.0.0 -d ".venv\plugin-wheels"')
            archive.writestr("Install-Enling.cmd", installer.replace("\n", "\r\n"))
            archive.writestr("Start-Enling.cmd", '@echo off\r\ncd /d "%~dp0"\r\nif not exist ".venv\\Scripts\\pythonw.exe" (echo Run Install-Enling.cmd first & pause & exit /b 1)\r\nstart "" ".venv\\Scripts\\pythonw.exe" "launch.py"\r\n')
            archive.writestr("requirements.txt", "# HTTP 请求、环境配置和插件签名验证\nrequests>=2.31.0\npython-dotenv>=1.0.0\ncryptography>=42.0.0\n# Windows 系统托盘和图标绘制\npystray==0.19.5\nPillow==12.2.0\n")
        stage.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建恩零 Windows 轻量执行器")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "lite")
    print(_build(parser.parse_args().out))
