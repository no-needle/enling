"""轻量版固定启动入口。发布包存放在安装目录，签名、版本、模块预检全部通过后才切换。"""
# pathlib 和 tempfile 将升级包暂存到同一磁盘，利用 replace 原子替换，保留原始安装目录。
from pathlib import Path
from tempfile import TemporaryDirectory
# os 固定可信公钥，sys 选择当前虚拟环境解释器并配置压缩包导入顺序。
import os
import sys
# subprocess 在独立进程预检新版，防止导入失败污染正在运行的桌面模块。
import subprocess
# zipfile 读取签名后的版本清单，re 限定三段数字版本，避免字符串排序误判。
from zipfile import ZipFile
import re
# requests 限制下载大小并禁止携带企业密钥跨站跳转。
import requests
# 沿用安装目录中的验签库，绝不能先导入下载包中的代码再验证自己。
import enling_runtime

ROOT = Path(__file__).resolve().parent
LIMIT = 4 * 1024 * 1024


def _number(text):
    if not re.fullmatch(r"[0-9]{1,9}(?:[.][0-9]{1,9}){2}", text):
        raise ValueError("客户端版本格式错误")
    return tuple(map(int, text.split(".")))


def _version(path):
    public = ROOT / "deploy/publisher.pem"
    if not public.is_file():
        raise ValueError("缺少可信发布公钥")
    os.environ["ENLING_PLUGIN_PUBLIC_KEY"] = str(public)
    enling_runtime.verify(path)
    with ZipFile(path) as archive:
        # 插件和执行器共用发布公钥，必须另验发行包格式，不能把授权插件当成客户端。
        names = archive.namelist()
        required = {"desktop.py", "executor.py", "gateway.py", "plugin_agent.py", "lease.py",
                    "enling_plugins.py", "executor.version"}
        if not required.issubset(names) or len(names) != len(set(names)):
            raise ValueError("执行器文件不完整")
        return _number(archive.read("executor.version").decode("ascii").strip())


def _stage(data, current):
    if len(data) > LIMIT:
        raise ValueError("升级包过大")
    with TemporaryDirectory(dir=ROOT) as folder:
        candidate = Path(folder) / "candidate.zip"
        candidate.write_bytes(data)
        version = _version(candidate)
        if version <= _number(current):
            return False
        # 仅加载桌面入口，不连接网关、不创建窗口、不领取任务。
        check = ("import sys;sys.path.insert(0,sys.argv[1]);import desktop,executor;"
                 "assert executor.VERSION==sys.argv[2]")
        subprocess.run([sys.executable, "-I", "-c", check, str(candidate), ".".join(map(str, version))],
                       cwd=folder, check=True, timeout=30)
        candidate.replace(ROOT / "active-client.zip")
        return True


def _update(hub, device, current):
    with requests.get(hub.base_url + "/api/plugins/device/executor", params={"device": device},
                      headers={"X-Auth-Token": hub.token, "X-Update-Key": os.environ["TASKHUB_UPDATE_WORKER_KEY"]},
                      timeout=20, stream=True, allow_redirects=False) as response:
        if response.status_code == 204:
            return False
        if response.status_code != 200:
            raise ValueError("更新服务不可用")
        return _stage(response.raw.read(LIMIT + 1, decode_content=True), current)


def _launch():
    # Windows 文件锁随进程退出自动释放，避免重复双击启动两个领单进程。
    import msvcrt
    # Tk 消息框只用于启动失败或重复启动，正常界面由 desktop 创建。
    from tkinter import messagebox
    with (ROOT / ".executor.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            messagebox.showinfo("恩零", "执行器已在运行，请从系统托盘打开。")
            return
        active = ROOT / "active-client.zip"
        if active.is_file():
            try:
                if _version(active) > _number((ROOT / "executor.version").read_text().strip()):
                    sys.path.insert(0, str(active))
            except Exception:
                messagebox.showwarning("恩零", "升级包校验失败，使用初始安装版本。")
        import desktop
        restart = desktop._show(ROOT, _update, "--tray" in sys.argv)
    if restart:
        subprocess.Popen([sys.executable, str(ROOT / "launch.py"), *sys.argv[1:]], cwd=ROOT)


if __name__ == "__main__":
    _launch()
