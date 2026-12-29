"""安装器离线自检。只读临时发行目录，不加载真实用户绑定，不执行任务或连接服务器。"""
# sys 和 pathlib 校验解释器及所有模块都来自解压目录。
import sys
from pathlib import Path
# tempfile 为插件依赖试装建立独立目录，退出即清理。
from tempfile import TemporaryDirectory
# subprocess 启动与真实插件相同的隔离解释器，排除主程序第三方包的影响。
import subprocess

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
# 下面这些模块必须能在无系统 Python 的情况下导入。Tk 创建后立即隐藏以验证 Tcl/Tk 资源路径。
import tkinter
import desktop
import launch
import executor
# cryptography 在绑定前确认随包签名公钥可解析。
from cryptography.hazmat.primitives.serialization import load_pem_public_key

if Path(sys.prefix).resolve() != root / "runtime":
    raise RuntimeError("当前解释器不属于安装包")
load_pem_public_key((root / "deploy/publisher.pem").read_bytes())
# 轻量执行器只携带通用协议和设备策略，不能打入业务包、平台 SDK 或开发目录。
assert (root / "deploy/plugin-access.json").is_file()
assert not any((root / name).exists() for name in ("apps","plugins","applications","platforms","domains","taskhub_server"))
window = tkinter.Tk()
window.withdraw()
window.destroy()
with TemporaryDirectory() as folder:
    subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                    "--no-cache-dir", "install", "--no-index", "--no-deps", "--no-compile",
                    "--find-links", root / ".venv/plugin-wheels", "--target", folder,
                    "Pillow==12.2.0", "openpyxl==3.1.5", "et_xmlfile==2.0.0"], check=True)
    subprocess.run([sys.executable, "-I", "-S", "-c",
                    "import sys;sys.path.insert(0,sys.argv[1]);import openpyxl;from PIL import Image", folder],
                   check=True)
