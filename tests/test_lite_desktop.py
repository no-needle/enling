"""桌面发行版回归。隔离发布密钥和用户目录，测试不修改注册表或连接真实企业。"""
# pathlib 定位临时发布包，sys 让测试使用当前虚拟环境，zipfile 检查安装脚本。
from pathlib import Path
import sys
from zipfile import ZipFile
# mock 在预检失败场景中模拟新版缺少依赖。
from unittest.mock import patch
# subprocess 用隔离解释器运行解压后的桌面代码。
import subprocess

# cryptography 生成一次性签名密钥，完整走生产签名和验签函数。
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
# pytest 管理临时目录、环境变量及可选的 Windows 窗口测试。
import pytest
# FastAPI 内存客户端验证设备下载路由，无需网络端口。
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scripts.build_lite import _build
from scripts import lite_boot
from taskhub_server.app.routers import plugins
import enling_runtime


@pytest.fixture
def release(tmp_path, monkeypatch):
    pack = _build(tmp_path)
    with ZipFile(pack) as archive:
        assert b"launch.py" in archive.read("Start-Enling.cmd")
        assert b"configure_worker" not in archive.read("Install-Enling.cmd")
        assert b"pystray" in archive.read("requirements.txt")
        archive.extractall(tmp_path)
    key = Ed25519PrivateKey.generate()
    private = tmp_path / "test.pem"
    public = tmp_path / "deploy/publisher.pem"
    private.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setattr(lite_boot, "ROOT", tmp_path)
    monkeypatch.setenv("ENLING_PLUGIN_PUBLIC_KEY", str(public))
    return enling_runtime.sign(pack, private, tmp_path / "signed")


def test_release_endpoint(release, monkeypatch):
    app = FastAPI()
    app.include_router(plugins.worker)
    app.dependency_overrides[plugins.require_token] = lambda: True
    monkeypatch.setattr(plugins, "_keys", lambda: {"demo": "a"*32})
    monkeypatch.delenv("ENLING_EXECUTOR_RELEASE", raising=False)
    client = TestClient(app)
    url = "/api/plugins/device/executor?device=demo"
    assert client.get(url).status_code == 403
    headers = {"X-Update-Key": "a"*32}
    assert client.get(url, headers=headers).status_code == 204
    monkeypatch.setenv("ENLING_EXECUTOR_RELEASE", str(release))
    assert client.get(url, headers=headers).content == release.read_bytes()
    release.write_bytes(b"bad")
    assert client.get(url, headers=headers).status_code == 503


def test_preserve_previous(release, tmp_path):
    data = release.read_bytes()
    active = tmp_path / "active-client.zip"
    active.write_bytes(b"old")
    assert not lite_boot._stage(data, "1.1.0")
    assert not lite_boot._stage(data, "2.0.0")
    with pytest.raises(ValueError):
        lite_boot._stage(b"X"+data[1:], "1.0.0")
    with patch.object(subprocess, "run", side_effect=OSError):
        with pytest.raises(OSError):
            lite_boot._stage(data, "1.0.0")
    assert active.read_bytes() == b"old"


@pytest.mark.skipif(sys.platform != "win32", reason="桌面入口使用 Windows 通知区域")
def test_desktop_start(release, tmp_path):
    pytest.importorskip("pystray")
    assert lite_boot._stage(release.read_bytes(), "1.0.0")
    # 仅创建隐藏窗口。模拟托盘的退出动作，不在测试机留下图标或开机启动设置。
    script = """
import sys,os
from pathlib import Path
sys.path.insert(0,os.path.abspath("active-client.zip"))
import desktop
from unittest.mock import patch
from contextlib import ExitStack
root=Path.cwd()
assert "active-client.zip" in desktop.__file__
config=root/".env"
config.write_text("ENLING_MEDIA_ROOT=media")
data=dict(TASKHUB_BASE_URL="https://example.invalid",DEVICE_ID="test",
          TASKHUB_TOKEN="temporary",TASKHUB_UPDATE_WORKER_KEY="k"*32)
with patch.object(desktop.executor.requests,"get") as get:
    response=get.return_value.__enter__.return_value
    response.status_code=403
    try:
        desktop._bind(root,data)
    except ValueError:
        pass
    else:
        raise AssertionError("拒绝授权后不应写入配置")
    assert config.read_text()=="ENLING_MEDIA_ROOT=media"
    response.status_code=200
    response.json.return_value=[]
    desktop._bind(root,data)
    values=desktop.dotenv_values(config)
    assert values["ENLING_MEDIA_ROOT"]=="media" and values["DEVICE_ID"]=="test"
    assert not get.call_args.kwargs["allow_redirects"]
with patch.object(desktop,"winreg") as registry:
    registry.KEY_READ=1
    registry.KEY_SET_VALUE=2
    registry.QueryValueEx.return_value=("another-install",0)
    desktop._startup(root,False)
    registry.DeleteValue.assert_not_called()
    desktop._startup(root,True)
    command=registry.SetValueEx.call_args.args[-1]
    assert "launch.py" in command and "--tray" in command
    registry.QueryValueEx.return_value=(command,0)
    desktop._startup(root,False)
    registry.DeleteValue.assert_called_once()
config.write_text("")
with ExitStack() as stack:
    stack.enter_context(patch.object(desktop, "_startup", return_value=False))
    def ready(icon,setup):
        setup(icon)
        icon.menu.items[1](icon)
    stack.enter_context(patch.object(desktop.pystray.Icon,"run_detached",ready))
    stack.enter_context(patch.object(desktop.pystray.Icon,"_show",lambda self:None))
    stack.enter_context(patch.object(desktop.pystray.Icon,"_update_icon",lambda self:None))
    stack.enter_context(patch.object(desktop.pystray.Icon,"_hide",lambda self:None))
    original=desktop.tk.Tk
    def hidden():
        app=original()
        app.withdraw()
        return app
    stack.enter_context(patch.object(desktop.tk,"Tk",hidden))
    assert not desktop._show(root,None)
"""
    subprocess.run([sys.executable,"-I","-c",script],cwd=tmp_path,timeout=12,check=True)
