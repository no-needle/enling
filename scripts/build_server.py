"""为 Windows x64 构建调度中心。复用执行器离线环境与安装向导，只收录运行所需的源文件和前端产物。"""
import argparse  # 构建机显式提供官方 Python 3.14 路径。
import shutil  # 白名单复制文件，禁止复制业务目录中的会话与数据。
import subprocess  # 用独立解释器离线安装依赖。
from pathlib import Path  # 根据项目目录定位静态资源。
from tempfile import TemporaryDirectory  # 隔离编译用的安装向导源码。
from scripts.build_setup import ROOT, _runtime, _icon, _setup

def _payload(base, wheels, stage):
    pip, flags = _runtime(base,wheels,stage)
    subprocess.run([*pip,"install",*flags,"--no-compile","fastapi","uvicorn","websockets",
                    "PyJWT","redis","pymysql","httpx","python-multipart","requests","Pillow","cryptography","python-dotenv"],check=True)
    for name in ("taskhub_server","common/taskhub"):
        for file in (ROOT/name).rglob("*.py"):
            if "data" in file.parts or "meshcentral" in file.parts:
                continue
            dest = stage/file.relative_to(ROOT)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(file,dest)
    for name in ("common/__init__.py","common/defaults.py","common/envload.py","common/runlog.py","apps/collection_jobs.py","enling_plugins.py","enling_runtime.py"):
        (stage/name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT/name,stage/name)
    # 服务只需要任务名称常量，不分发依赖浏览器和店铺凭据的业务实现。
    (stage/"apps/feishu").mkdir()
    job = next(line for line in (ROOT/"apps/feishu/prepare_product.py").read_text("utf8").splitlines() if line.startswith("JOB_NAME ="))
    (stage/"apps/feishu/prepare_product.py").write_text(job+"\n",encoding="utf8")
    shutil.copytree(ROOT/"web/taskhub-admin/dist",stage/"public")
    shutil.copyfile(ROOT/"scripts/server_launch.py",stage/"launch.py")
    shutil.copyfile(ROOT/"scripts/verify_server.py",stage/"verify_install.py")
    _icon(stage)
    (stage/"server.install").write_text("Enling Server",encoding="ascii")

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--python-home",required=True,type=Path)
    cli.add_argument("--out",type=Path,default=ROOT/"dist/setup")
    args=cli.parse_args()
    # 共用同一套文件锁、覆盖安装回退及两次解包自检，独立目录和快捷方式避免覆盖执行器。
    with TemporaryDirectory() as temp:
        source=Path(temp)/"Server.cs"
        code=(ROOT/"scripts/EnlingSetup.cs").read_text("utf8")
        for old,new in [("桌面执行器","调度中心"),("执行器","调度中心"),("绑定企业设备","设置管理员并登录"),
                        ('"Executor"','"Server"'),("desktop.install","server.install"),(".executor.lock",".server.lock"),
                        ("pythonw.exe","python.exe")]:
            assert old in code
            code=code.replace(old,new)
        source.write_text(code,"utf8")
        print(_setup(args.python_home.resolve(),ROOT/".tmp/setup-wheels",args.out.resolve(),
                     payload=_payload,name="Enling-Server-Setup.exe",source=source))

