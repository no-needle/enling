"""独立 SDK 的交付边界。子进程只加载导出的 wheel，不借用工作区入口。"""
import json  # 从应用真实锁文件获取内部依赖。
from pathlib import Path  # 将临时安装目录和项目目录分开。
import subprocess  # 新解释器隔离模块缓存及环境变量。
import sys  # 子进程使用同一 Python 版本。
from zipfile import ZipFile  # 纯 Python wheel 可按最终安装布局解压。

import pytest  # 按真实工程覆盖不同依赖图的遍历顺序。
from enling_adk.wheel import _resolve, _wheel


def test_browser_dependencies_and_legacy_alias():
    import importlib  # 检查重复导入使用同一份租约状态。
    import taskhub_gateway.lease as current
    assert importlib.import_module("taskhub_gateway.lease") is current
    manifest = Path(__file__).resolve().parents[1] / "sdks/browser/sdk.json"
    spec = json.loads(manifest.read_text("utf8"))
    packages = _resolve({spec["name"]: spec["version"]}, complete=False)
    assert set(packages) == {"taskhub-browser", "taskhub-core", "taskhub-gateway"}


@pytest.mark.parametrize("job", ["bianjie_goods_overview", "pdd_crawler", "pdd_daily_unit"])
def test_rebuild_from_installed_sdks(tmp_path, job):
    # 使用带采集库和平台依赖的真实应用，覆盖 SQL 仅随开发包交付的约束。
    root = Path(__file__).resolve().parents[1]
    source = root / "applications" / job
    config = json.loads((source / "app.json").read_text("utf8"))
    site = tmp_path / "site-packages"
    from enling_adk.dependencies import _development
    for spec, files in _development(config).values():
        with ZipFile(_wheel(spec, files, tmp_path)) as wheel:
            wheel.extractall(site)
    assert (site / "taskhub_collection/sql/schema.sql").is_file()
    project = tmp_path / source.name
    for name in ["app.json", "pyproject.toml", "requirements.lock", *config["project_sources"], *config["development_files"]]:
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((source / name).read_bytes())
    subprocess.run([sys.executable, "-I", "-c", """
import sys  # 插入临时安装目录，禁止从源码仓库补全依赖。
from pathlib import Path  # 确认构建工具来自开发包。
sys.path.insert(0, sys.argv[1])
from enling_adk.builder import _build
import enling_adk
assert Path(enling_adk.__file__).is_relative_to(sys.argv[1])
_build(Path("app.json"), Path("dist"))
""", str(site)], cwd=project, check=True)
    with ZipFile(next((project / "dist").glob("*.zip"))) as archive:
        assert "taskhub_collection/repository.py" in archive.namelist()
        assert not any(key.startswith(("common/", "enling_adk/", "taskhub_collection/sql/")) for key in archive.namelist())


def test_app_credentials_are_private(tmp_path, monkeypatch):
    """用两个实际执行包验证宿主、共享文件、任务目录、二次加载和版本绑定。"""
    import os  # 检查子进程没有修改父进程状态。
    from enling_adk.scaffold import _create
    from enling_adk.builder import _build
    from taskhub_runtime.engine import _execute_release

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("HOST_ONLY", "host")
    (tmp_path / ".env").write_text("ROOT_ONLY=shared", "utf8")
    for name in ("first_probe", "second_probe"):
        project = _create(tmp_path, name, standalone=True)
        (project / "main.py").write_text("""
import os  # 在导入和执行两个阶段观察环境，防止初始化读到其他凭据。
from taskhub_core.envload import load_envs
initial = os.environ.get("PROBE")

def run(payload):
    load_envs("config/first_probe")
    return {"ok": True, "before": initial, "after": os.getenv("PROBE"),
            "leaked": any(k in os.environ for k in ("HOST_ONLY", "ROOT_ONLY")), "own": "FIRST_ONLY" in os.environ}
""", "utf8")
        app = tmp_path / "runtime/applications" / name
        app.mkdir(parents=True)
        (app / ".env").write_text("PROBE=" + name, "utf8")
        if name == "first_probe":
            (app / ".env").write_text("PROBE=first_probe\nFIRST_ONLY=yes", "utf8")
        else:
            (app / "profiles/customer").mkdir(parents=True)
            (app / "profiles/customer/.env").write_text("PROBE=private", "utf8")
            (app / "bindings").mkdir()
            (app / "bindings/1.0.0").write_text("customer", "utf8")
        release = tmp_path / "releases" / name
        with ZipFile(_build(project / "app.json", tmp_path)) as archive:
            archive.extractall(release)
        result = _execute_release(release, {}, python=sys.executable, packages=["../first_probe", "config/first_probe"])
        expected = name if name == "first_probe" else "private"
        assert result["before"] == result["after"] == expected
        assert not result["leaked"]
        assert result["own"] is (name == "first_probe")
    assert os.getenv("HOST_ONLY") == "host"


def test_immutable_application_and_lock(tmp_path):
    from enling_adk.scaffold import _create
    from enling_adk.dependencies import _sync
    from enling_adk.repository import _publish, _history

    project = _create(tmp_path, "version_probe", standalone=True)
    manifest = project / "app.json"
    _sync(manifest, ["taskhub-sms"])
    config = json.loads(manifest.read_text("utf8"))
    assert "taskhub-db" in config["sdk_lock"] and "taskhub-browser" not in config["sdk_lock"]
    store = tmp_path / "store"
    _publish(manifest, store)
    _publish(manifest, store)
    assert len(list(_history(store))) == 1
    with (project / "main.py").open("a", encoding="utf8") as file:
        file.write("\n# 同一版本不能覆盖旧包。\n")
    with pytest.raises(ValueError, match="升级版本"):
        _publish(manifest, store)
    assert len(list(_history(store))) == 1


def test_third_party_checks_are_declared():
    """禁止自检依赖开发机偶然安装的模块，映射导入名和发行名不一致的常用库。"""
    aliases = {"cv2": "opencv-python-headless", "PIL": "pillow", "dotenv": "python-dotenv"}
    root = Path(__file__).resolve().parents[1]
    for path in (root / "applications").glob("*/app.json"):
        config = json.loads(path.read_text("utf8"))
        if config.get("delivery") == "signed":
            continue
        packages = _resolve(config["sdk_lock"])
        provided = {name.split("/")[0] for _, files in packages.values() for name in files}
        external = {pin.split("==")[0].lower() for pin in config["dependencies"]}
        for check in config["checks"]:
            module = check.split(".")[0]
            if module not in provided | {"applications"} | sys.stdlib_module_names:
                assert aliases.get(module, module).lower() in external, (path, check)


def test_migrate_device_env(tmp_path):
    """迁移复现旧覆盖顺序，客户配置不继承默认值，拒绝覆盖已经使用的目录。"""
    from scripts.migrate_application_env import _migrate
    from taskhub_core.envload import _app_values, _bound_base
    old = tmp_path / "config/applications/demo"
    manifest = tmp_path / "app.json"
    manifest.write_text(json.dumps({"app_id": "demo", "env_packages": ["shop"],
                                   "development_files": ["config/product/.env.example"]}), "utf8")
    for name, content in {".env": "DEFAULT_ONLY=demo", "config/shop/.env": "KEY=one",
                          "config/product/.env": "KEY=two", "profiles/client/.env": "KEY=own",
                          "bindings/1.0.0": "client"}.items():
        file = old / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, "utf8")
    _migrate(tmp_path, manifest)
    target = tmp_path / "runtime/applications/demo"
    assert _app_values(target, {})[0] == {"DEFAULT_ONLY": "demo", "KEY": "two"}
    assert _app_values(_bound_base(target, "1.0.0"), {})[0] == {"KEY": "own"}
    assert (old / ".env").read_text("utf8") == "DEFAULT_ONLY=demo"
    with pytest.raises(ValueError, match="已有配置"):
        _migrate(tmp_path, manifest)


def test_only_single_env_per_project(tmp_path):
    """即使旧文件仍在，也不允许从嵌套目录、宿主变量或调度消息补充凭据。"""
    from taskhub_core.envload import _app_values
    nested = tmp_path / "config/shop"
    nested.mkdir(parents=True)
    (nested / ".env").write_text("OTHER=shared", "utf8")
    (tmp_path / ".env").write_text("OWN=local", "utf8")
    assert _app_values(tmp_path, {"env_packages": ["shop"]})[0] == {"OWN": "local"}
    for path in (Path(__file__).parents[1] / "applications").glob("*/app.json"):
        config = json.loads(path.read_text("utf8"))
        if config.get("delivery") != "signed":
            assert not config.get("env_packages")
            assert path.with_name(".env.example").is_file()
            assert not list(path.parent.glob("config/**/.env.example"))
