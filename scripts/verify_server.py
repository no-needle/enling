"""安装前使用临时数据库验证离线服务、管理界面、鉴权与配置持久化，不使用企业数据。"""
import os  # 仅修改验证子进程环境。
import sys  # -I 模式下显式加入安装目录。
import secrets  # 随机验证凭据不写入包。
from pathlib import Path  # 定位临时安装根目录。
from tempfile import TemporaryDirectory  # 隔离测试数据。
from fastapi.testclient import TestClient  # 在进程内完成 ASGI 生命周期和接口验证。
sys.path.insert(0,str(Path(__file__).resolve().parent))
with TemporaryDirectory() as folder:
    secret=secrets.token_urlsafe(48)
    os.environ.update(TASKHUB_ADMIN_USER="admin",TASKHUB_ADMIN_PASSWORD=secret,TASKHUB_TOKEN=secret,
                      TASKHUB_JWT_SECRET=secrets.token_urlsafe(48),TASKHUB_SEED="0",
                      ENLING_SERVER_CONFIG=str(Path(folder)/"settings.json"))
    # 在真实发行目录中禁止业务源码和占位模块回流，避免导入失败被开发机路径掩盖。
    root = Path(__file__).resolve().parent
    assert not any((root / name).exists() for name in (
        "apps", "applications", "domains", "platforms", "scheduler", "taskhub_sdk",
        "doudian", "pdd", "tmall", "bianjie", "kwaixiaodian"))
    assert (root / "taskhub_contracts/workflows/forms.json").is_file()
    from launch import _web
    from taskhub_server.app.main import create_app
    from taskhub_server.app import server_options
    with TestClient(_web(create_app(db_path=Path(folder)/"test.db"))) as c:
        assert c.get("/health").json()["ok"]
        assert "assets/" in c.get("/server-settings").text
        url="/api/admin/settings/server"
        assert c.get(url).status_code==401
        assert c.get(url,headers={"X-Auth-Token":secret}).status_code==403
        jwt=c.post("/api/auth/login",json={"username":"admin","password":secret}).json()["access_token"]
        c.headers["Authorization"]="Bearer "+jwt
        assert c.get(url).status_code==200 and secret not in c.get(url).text
        assert c.put(url,json={"TASKHUB_PORT":"99999"}).status_code==422
        assert c.put(url,json={"PATH":"invalid"}).status_code==422
        assert c.put(url,json={"TASKHUB_PORT":"8099","TASKHUB_MYSQL_PASSWORD":secret}).status_code==200
        assert secret not in c.get(url).text
        server_options._apply()
        assert os.environ["TASKHUB_PORT"]=="8099"

