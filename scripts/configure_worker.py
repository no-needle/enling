"""首次安装交互配置。口令不进入命令行，不覆盖已有企业配置。"""
from getpass import getpass
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
from dotenv import dotenv_values


def main():
    root = Path(__file__).resolve().parents[1]
    # 轻量执行器的安装目录本身即为组件目录。
    config = root / "scheduler" / ".env" if (root / "scheduler/__main__.py").is_file() else root / ".env"
    current = dotenv_values(config)
    additions = {}
    for key, title, secret in (
        ("TASKHUB_BASE_URL", "企业调度中心 HTTPS 地址", False),
        ("DEVICE_ID", "设备编号", False),
        ("TASKHUB_TOKEN", "企业网关令牌", True),
        ("TASKHUB_UPDATE_WORKER_KEY", "设备专用更新密钥", True),
    ):
        if current.get(key):
            continue
        value = (getpass if secret else input)(title + "：").strip()
        if not value or any(c in value for c in ("'", "\n", "\r", "\\", "${")):
            raise SystemExit("配置值为空或格式不正确")
        additions[key] = value
    settings = current | additions
    url = urlsplit(settings["TASKHUB_BASE_URL"])
    if not url.hostname or url.scheme != "https" or url.path.strip("/") or url.query or url.fragment or url.username:
        raise SystemExit("请输入企业调度中心的 HTTPS 根地址")
    if len(settings["TASKHUB_UPDATE_WORKER_KEY"]) < 24:
        raise SystemExit("设备专用密钥不能少于 24 位")
    wheels = root / ".venv" / "plugin-wheels"
    if not current.get("ENLING_WHEELHOUSE"):
        subprocess.run([sys.executable, "-m","pip","download","--only-binary=:all:","--no-deps",
                        "Pillow==12.2.0","openpyxl==3.1.5","et_xmlfile==2.0.0","-d",str(wheels)],check=True)
        additions["ENLING_WHEELHOUSE"] = wheels.as_posix()
    if not current.get("ENLING_PLUGIN_PUBLIC_KEY"):
        public = root / "deploy" / "publisher.pem"
        if not public.is_file():
            raise SystemExit("缺少官方签名公钥")
        additions["ENLING_PLUGIN_PUBLIC_KEY"] = public.as_posix()
    if "ENLING_PLUGIN_SYNC" not in current:
        additions["ENLING_PLUGIN_SYNC"] = "1"
    if additions:
        with config.open("a",encoding="utf8") as out:
            out.write("\n" + "".join(f"{k}='{v}'\n" for k,v in additions.items()))
    print("执行器已就绪。素材和报表目录请分别配置 ENLING_MEDIA_ROOT 和 ENLING_REPORT_ROOT。")


if __name__ == "__main__":
    main()
