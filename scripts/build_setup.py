"""构建仅面向 Windows x64 的恩零离线安装器。使用独立的 CPython 发行目录，不复制开发环境的第三方包。"""
# argparse 接收构建机的 Python 目录、离线轮子缓存与发布位置。
import argparse
# os 定位 Windows 自带的 .NET Framework 编译器。
import os
# pathlib 统一控制白名单路径和输出文件。
from pathlib import Path
# shutil 仅复制解释器发行文件，subprocess 调用指定的解释器和编译器。
import shutil
import subprocess
# tempfile 隔离本次打包，zipfile 压缩资源供安装器离线释放。
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED
# Pillow 生成 Windows 多分辨率图标，沿用恩零品牌蓝与文字标识。
from PIL import Image, ImageDraw, ImageFont

from scripts.build_lite import _build

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ["requests==2.32.5", "python-dotenv==1.1.1", "cryptography==49.0.0", "pystray==0.19.5", "Pillow==12.2.0"]
OFFLINE = ["Pillow==12.2.0", "openpyxl==3.1.5", "et_xmlfile==2.0.0"]


def _runtime(base, wheels, stage):
    runtime = stage / "runtime"
    runtime.mkdir(parents=True)
    for name in ("python.exe", "pythonw.exe", "python314.dll", "python3.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copyfile(base / name, runtime / name)
    # 标准库与 Tcl/Tk 由官方 x64 CPython 3.14 提供。排除用户安装的模块、启动钩子和缓存。
    for directory in ("Lib", "DLLs", "tcl"):
        shutil.copytree(base / directory, runtime / directory, ignore=shutil.ignore_patterns(
            "site-packages", "__pycache__", "*.pyc", "sitecustomize.py", "usercustomize.py", "*.pth",
            "idlelib", "turtledemo", "test", "tests", "*.pdb"))
    exe = runtime / "python.exe"
    # 从标准库捆绑的 pip 启动，安装和插件依赖准备都禁止联网。
    subprocess.run([exe, "-I", "-m", "ensurepip", "--default-pip"], check=True)
    pip = [exe, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]
    flags = ["--no-index", "--find-links", str(wheels), "--only-binary=:all:"]
    return pip, flags


def _payload(base, wheels, stage):
    pip, flags = _runtime(base, wheels, stage)
    subprocess.run([*pip, "install", *flags, "--no-compile", *DESKTOP], check=True)
    subprocess.run([*pip, "download", *flags, "--no-deps", "-d", stage / ".venv/plugin-wheels", *OFFLINE], check=True)
    # 复用轻量版发布清单，避免两个入口的更新公钥或版本号出现偏差。
    with ZipFile(_build(stage.parent)) as archive:
        for name in archive.namelist():
            if name.endswith((".cmd", ".txt")) or name.startswith("scripts/"):
                continue
            archive.extract(name, stage)
    shutil.copyfile(ROOT / "scripts/verify_install.py", stage / "verify_install.py")
    _icon(stage)
    (stage / "desktop.install").write_text("Enling Desktop", encoding="ascii")


def _icon(stage):
    icon = Image.new("RGB", (256,256), "#315bff")
    font = ImageFont.truetype("arialbd.ttf", 154)
    ImageDraw.Draw(icon).text((128,130), "N⁰", fill="white", font=font, anchor="mm")
    icon.save(stage / "enling.ico")


def _setup(base, wheels, out, *, payload=_payload, name="Enling-Setup.exe", source=None):
    out.mkdir(exist_ok=True, parents=True)
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    # 使用较短的工作目录，避免 .NET Framework 在超长的用户临时目录中解压失败。
    (ROOT / ".tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".tmp") as temp:
        folder = Path(temp)
        stage = folder / "payload"
        payload(base, wheels, stage)
        bundle = folder / "payload.zip"
        with ZipFile(bundle, "w", ZIP_DEFLATED) as archive:
            for file in stage.rglob("*"):
                if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc" and file.parent != stage / "runtime/Scripts":
                    archive.write(file, file.relative_to(stage))
        setup = folder / name
        subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
                        "/reference:System.IO.Compression.dll", "/reference:System.Windows.Forms.dll",
                        "/reference:System.Drawing.dll", "/reference:Microsoft.CSharp.dll",
                        "/win32icon:" + str(stage / "enling.ico"), "/resource:" + str(bundle) + ",payload",
                        "/out:" + str(setup), source or ROOT / "scripts/EnlingSetup.cs"], check=True)
        # 验证路径只解压到临时目录并运行自检，不创建桌面快捷方式或写入用户配置。
        result = subprocess.run([setup, "/verify"], cwd=folder, timeout=240)
        if result.returncode:
            failure = folder / "verify-error.txt"
            raise RuntimeError(failure.read_text(encoding="utf8") if failure.exists() else "安装器自检失败")
        setup.replace(out / setup.name)
    return out / name


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="打包恩零离线安装器")
    cli.add_argument("--python-home", type=Path, required=True)
    cli.add_argument("--wheels", type=Path, default=ROOT / ".tmp/setup-wheels")
    cli.add_argument("--out", type=Path, default=ROOT / "dist/setup")
    args = cli.parse_args()
    print(_setup(args.python_home.resolve(), args.wheels.resolve(), args.out.resolve()))
