"""在临时目录验证最小部署、独立进程和组合节点路由，不访问外部业务。"""

import json  # 创建测试入口和协议数据。
from pathlib import Path  # 获取本地源码根目录。
import shutil  # 复制最小运行文件，不复制环境变量和登录态。
import sqlite3  # 验证独立进程按运行编号回传任务日志。
import subprocess  # 新进程避免复用 pytest 已缓存的业务模块。
import sys  # 使用当前测试解释器。
from unittest.mock import Mock  # 模拟设备心跳和租约。
import zipfile  # 核对试点安装包的文件范围。

import pytest  # 提供临时目录、参数化和异常断言。

from scripts.release_sources import _host_source
from scheduler import heartbeat, worker
from taskhub_sdk import runtime
from taskhub_sdk.__main__ import _activate, _build, _bundle, _install
from taskhub_server.app import catalog, store
from taskhub_server.app.db import Database

ROOT = Path(__file__).resolve().parents[1]


def _copy_runtime(target):
    # 按真实发行包布局复制系统 SDK，测试进程不应依赖仓库入口。
    (target / "taskhub_contracts").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_host_source(ROOT, "taskhub_contracts/__init__.py"), target / "taskhub_contracts/__init__.py")
    for sdk in ("core", "gateway"):
        source = ROOT / "sdks" / sdk / "src" / ("taskhub_" + sdk)
        shutil.copytree(source, target / source.name, ignore=shutil.ignore_patterns("__pycache__", "*.md"))


def test_empty_deployment(tmp_path):
    # 两端分开验证，避免把 Server 和 Worker 塞到同一目录掩盖交叉导入。
    # 恩零网关还验证签名插件，所需的两个运行库均不含平台业务。
    for name in ("enling_plugins.py", "enling_runtime.py"):
        shutil.copyfile(_host_source(ROOT, name), tmp_path / name)
    _copy_runtime(tmp_path)
    for name in ("taskhub_contracts", "taskhub_server"):
        shutil.copytree(_host_source(ROOT, name), tmp_path / name, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
            "__pycache__", ".env*", "*.db*", "data", "logs", "*.sqlite*"))
    subprocess.run([sys.executable, "-Es", "-c", """
import importlib.util, sys
from pathlib import Path
sys.path[:] = [p for p in sys.path if Path(p).parent.parent.name != "sdks"]
assert importlib.util.find_spec("apps") is None
from taskhub_server.app.main import create_app
assert importlib.util.find_spec("scheduler") is None
assert importlib.util.find_spec("taskhub_sdk") is None
"""], cwd=tmp_path, check=True)
    device = tmp_path / "worker-only"
    _copy_runtime(device)
    for name in ("taskhub_contracts", "taskhub_sdk", "taskhub_runtime", "scheduler"):
        shutil.copytree(_host_source(ROOT, name), device / name, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
            "__pycache__", ".env*", "*.db*", "data", "logs", "*.sqlite*"))
    subprocess.run([sys.executable, "-Es", "-c", """
import importlib.util, sys
from pathlib import Path
sys.path[:] = [p for p in sys.path if Path(p).parent.parent.name != "sdks"]
assert importlib.util.find_spec("taskhub_server") is None
assert importlib.util.find_spec("applications") is None
from scheduler import worker
from taskhub_sdk.registry import list_jobs
worker.ensure_builtin_jobs_loaded()
assert list_jobs() == []
"""], cwd=device, check=True)


def test_listing_is_lazy():
    subprocess.run([sys.executable, "-Es", "-c", """
import sys
from taskhub_sdk import local
assert "feishu_prepare_product" in local.list_jobs()
assert "applications.feishu_prepare_product.main" not in sys.modules
local.get_job("bianjie_goods_overview")
assert "doudian" not in sys.modules
"""], cwd=ROOT, check=True)


def test_dispatch_only_installed_nodes(tmp_path):
    conn = Database(tmp_path / "routing.sqlite").conn
    for job in ("prepare", "publish"):
        store.create_dispatch_task(conn, job=job)
    catalog.heartbeat_rpa(conn, "empty", meta={"installed_jobs": []})
    catalog.heartbeat_rpa(conn, "target", meta={"installed_jobs": ["publish"]})
    conn.commit()
    assert store.take_dispatch_task(conn, device_id="empty") is None
    assert store.take_dispatch_task(conn, device_id="target")["job"] == "publish"
    # 旧版设备没有该字段，过渡期间保留原来的领单协议。
    assert store.take_dispatch_task(conn, device_id="legacy")["job"] == "prepare"


@pytest.mark.parametrize("job", ["feishu_query_records", "bianjie_goods_overview", "feishu_prepare_product", "feishu_link_split"])
def test_archive_contains_no_other_apps(tmp_path, job):
    _build(ROOT / "applications" / job / "app.json", tmp_path)
    with zipfile.ZipFile(next(tmp_path.glob("*.zip"))) as bundle:
        names = bundle.namelist()
        assert all(name.endswith(".py") or name == "app.json" for name in names)
        assert not any(name.startswith(("apps/", "pdd/", "doudian/", "tmall/")) for name in names)
        assert ("bianjie/client.py" in names) == job.startswith("bianjie")


def test_installed_process_and_rollback(tmp_path, monkeypatch):
    # 老版本会把日志写到设备的应用专属目录，测试必须同时隔离版本库和设备目录。
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path / "device"))
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path))
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    # 测试中复用本机解释器，实际启动独立进程，避免联网下载 pip 依赖。
    monkeypatch.setattr(runtime, "_python", lambda release: Path(sys.executable))
    monkeypatch.setattr("taskhub_runtime.installer._python", runtime._python)
    monkeypatch.setattr("taskhub_runtime.versions._python", runtime._python)
    for version in ("1.0.0", "2.0.0"):
        release = tmp_path / "example" / version
        release.mkdir(parents=True)
        _copy_runtime(release)
        for package in ("taskhub_sdk", "taskhub_runtime", "taskhub_contracts"):
            shutil.copytree(_host_source(ROOT, package), release / package, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "__pycache__", ".env*", "*.db*"))
        (release / "ready").touch()
        (release / "app.json").write_text(json.dumps({"app_id": "example", "version": version, "protocol_version": 1, "entrypoint": "sample:run"}))
        (release / "sample.py").write_text(
            f'def run(payload): return dict(ok=True, version="{version}", value=payload["value"])')
        _activate("example", version)
    from taskhub_sdk.__main__ import _activate_group
    with pytest.raises(ValueError):
        _activate_group([("example", "1.0.0"), ("missing", "1.0.0")])
    assert runtime.active_release("example").name == "2.0.0"
    # 第二条写入由数据库中断，确认已写入的第一条也会回滚。
    import sqlite3  # 仅在测试设备上创建故障触发器，模拟事务中途写入失败。
    from contextlib import closing  # 在 Windows 上及时释放文件。
    with closing(sqlite3.connect(tmp_path / "activation.sqlite")) as db:
        db.execute("""CREATE TRIGGER stop_second BEFORE INSERT ON active
                      WHEN NEW.version='2.0.0' BEGIN SELECT RAISE(ABORT, 'test'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            _activate_group([("example", "1.0.0"), ("example", "2.0.0")])
        assert runtime.active_release("example").name == "2.0.0"
        db.execute("DROP TRIGGER stop_second")
    prior = runtime.active_release("example")
    _activate("example", "1.0.0")
    with pytest.raises(ValueError):
        _activate("example", "3.0.0")
    hub = Mock(base_url="http://127.0.0.1", token="test-only")
    heartbeat.send_heartbeats(hub, "device")
    assert hub.heartbeat_rpa.call_args.kwargs["meta"]["app_versions"] == {"example": "1.0.0"}
    assert runtime.execute_release(prior, {"value": 3})["version"] == "2.0.0"
    renew = Mock()
    spool = tmp_path / "logs.db"
    with sqlite3.connect(spool) as db:
        db.execute("CREATE TABLE pending(run_id TEXT, created_at REAL, content TEXT)")
    result = worker._run_isolated_job(hub, "example", {"value": 7}, "t", "r", spool, renew)
    with sqlite3.connect(spool) as db:
        assert db.execute("SELECT 1 FROM pending WHERE run_id='r' AND content LIKE '%job end%'").fetchone()
    # SDK 本地调用应命中安装版本。故意损坏入口后，心跳不能用同名源码冒充可用版本。
    from taskhub_sdk import local
    assert local.list_jobs() == ["example"]
    assert local.run_job("example", {"value": 1})["version"] == "1.0.0"
    (runtime.active_release("example") / "sample.py").unlink()
    monkeypatch.delenv("TASKHUB_INSTALLED_ONLY")
    assert runtime.available_jobs(["example", "other"]) == (["other"], {})
    assert result["value"] == 7 and result["version"] == "1.0.0"
    renew.assert_called()


def test_bundle_failure_preserves_active_versions(tmp_path, monkeypatch):
    """模拟第二个成员安装失败，验证首个成员不会提前切换。"""
    # 套件和成员可独立升级，模拟安装时分别读取版本，避免测试强制两者同步发版。
    manifest = ROOT / "deploy/bundles/feishu_links.json"
    bundle = json.loads(manifest.read_text("utf8"))
    version = bundle["apps"]["feishu_query_records"]
    _bundle(manifest, tmp_path)
    archive = tmp_path / f"feishu_links-{bundle['version']}.zip"
    standalone = _build(ROOT / "applications/feishu_query_records/app.json", tmp_path)
    with zipfile.ZipFile(archive) as package:
        assert package.read(standalone.name) == standalone.read_bytes()
    stage = Mock(side_effect=[("feishu_query_records", version), RuntimeError("安装失败")])
    activate = Mock()
    monkeypatch.setattr("taskhub_runtime.installer._stage", stage)
    monkeypatch.setattr("taskhub_runtime.installer._activate", activate)
    with pytest.raises(RuntimeError, match="安装失败"):
        _install(archive)
    activate.assert_not_called()


def test_publish_archive_is_standalone(tmp_path):
    """模拟不带原始仓库的 Worker，仅解包源码并执行不会访问平台的防重样例。"""
    app = ROOT / "applications" / "doudian_publish"
    archive = _build(app / "app.json", tmp_path)
    release = tmp_path / "release"
    with zipfile.ZipFile(archive) as package:
        assert {name.split("/")[0] for name in package.namelist()} == {
            "app.json", "applications", "taskhub_core", "taskhub_gateway", "taskhub_sms", "taskhub_db",
            "taskhub_feishu", "taskhub_phone", "taskhub_browser", "doudian", "domains", "taskhub_sdk",
            "taskhub_runtime", "taskhub_contracts",
        }
        assert all(name == "app.json" or name.endswith(".py") for name in package.namelist())
        assert all(not name.startswith("applications/") or name.startswith("applications/doudian_publish/")
                   for name in package.namelist())
        package.extractall(release)
    task = json.loads((app / "jobs/offline.json").read_text(encoding="utf-8"))
    output = tmp_path / "result.json"
    device = tmp_path / "device"
    device.mkdir()
    message = json.dumps({"payload": task["payload"], "root": str(device)})
    subprocess.run([sys.executable, "-Es", "-m", "taskhub_sdk.runner", str(output)],
                   cwd=release, check=True, input=message.encode(), timeout=30)
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["ok"] and result["report"]["skipped"]
    assert Path(result["log_file"]).is_relative_to(device)


def test_device_paths_survive_package_upgrade(tmp_path, monkeypatch):
    """不同版本按同一设备根定位待审核回执、登录会话和浏览器目录。"""
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    for key in ("CHROME_USER_DATA_DIR", "CHROME_AUTOMATION_USER_DATA_DIR", "DOUDIAN_CHROME_USER_DATA_DIR"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run([sys.executable, "-Es", "-c", """
from pathlib import Path
import os
from types import SimpleNamespace
from taskhub_browser import automation_user_data_dir
from doudian.client import DEFAULT_SESSION_PATH
from domains.doudian_publishing.auto import pending_receipt_path
root = Path(os.environ["TASKHUB_RUNTIME_ROOT"])
assert DEFAULT_SESSION_PATH == root / "runtime/doudian" / ".doudian_session.json"
assert automation_user_data_dir() == root / ".chrome_automation_profile"
loader = SimpleNamespace(app_token="demo", product_table="demo")
assert pending_receipt_path(loader, "recDemo", "shop").parent == root / ".cache" / "doudian-pending"
"""], cwd=ROOT, check=True)


def test_deployment_and_application_index():
    """防止套件目录再次分散，确保签名与普通应用都能查到输入、输出和入口。"""
    folder = ROOT / "deploy" / "bundles"
    assert (folder / "all_applications.json").is_file()
    assert not (ROOT / "bundles").exists()
    groups = set()
    for path in folder.glob("*.json"):
        spec = json.loads(path.read_text("utf8"))
        members = frozenset(spec["apps"].items())
        assert spec["app_id"] == path.stem and len(members) > 1 and members not in groups
        groups.add(members)
    apps = ROOT / "applications"
    index = (apps / "输入输出.md").read_text("utf8")
    for path in apps.glob("*/app.json"):
        job = json.loads(path.read_text("utf8"))["app_id"]
        assert index.count(f"[`{job}`]({path.parent.name}/main.py)") == 1
        readme = path.with_name("README.md").read_text("utf8")
        assert "## 输入与输出" in readme and "**输入**" in readme and "**输出**" in readme


def test_publish_bundles_share_exact_versions():
    """分机包和一体包需锁定相同版本，平台扩展不应再把查询节点装进平台包。"""
    from taskhub_contracts.publishing import PUBLISH_FLOWS, PRODUCT_STEPS

    def members(name):
        return json.loads((ROOT / "deploy" / "bundles" / f"{name}.json").read_text("utf8"))["apps"]

    upstream = members("publish_upstream")
    nodes = members("doudian_publish_nodes")
    assert tuple(upstream) == PRODUCT_STEPS
    assert tuple(nodes) == ("doudian_publish", PUBLISH_FLOWS["doudian_publish"]["review"])
    assert members("doudian_auto_publish") == {**upstream, **nodes}
    for job, version in {**upstream, **nodes}.items():
        assert json.loads((ROOT / "applications" / job / "app.json").read_text("utf8"))["version"] == version


def test_scoped_query_rejects_other_shop(monkeypatch):
    """应用本身核对返回行，错误的筛选条件不能使其他店铺的记录进入队列。"""
    from applications.feishu_query_records import main

    for key in ("FEISHU_QUERY_APP_TOKEN", "FEISHU_QUERY_TABLE_ID", "FEISHU_APP_ID", "FEISHU_APP_SECRET"):
        monkeypatch.setenv(key, "example")
    client = Mock()
    monkeypatch.setattr(main, "BitableClient", Mock(return_value=client))
    fields = {"销售店铺": "示例_抖音", "销售渠道": "抖音", "上架状态": "待上架"}
    client.list_records.return_value = [{"record_id": "recOne", "fields": fields}]
    payload = {"product_scope": {"shop": "示例", "channel": "抖音"}}
    assert main.run(payload)["items"] == [{"record_id": "recOne"}]
    fields["销售店铺"] = "其他"
    with pytest.raises(ValueError):
        main.run(payload)


def test_all_projects_and_bundles(tmp_path):
    """每个应用都能从开发工程构建，只携带本应用源码，套件版本与独立分发保持一致。"""
    projects = {path.parent.name: path for path in (ROOT / "applications").glob("*/app.json") if json.loads(path.read_text("utf8")).get("delivery") != "signed"}
    versions = {}
    for job, path in projects.items():
        config = json.loads(path.read_text("utf8"))
        versions[job] = config["version"]
        assert config["entrypoint"] == f"applications.{job}.main:run"
        assert "main.py" in config["project_sources"]
        assert any(name.startswith("tests/test_") for name in config["development_files"])
        with zipfile.ZipFile(_build(path, tmp_path)) as archive:
            names = set(archive.namelist())
            assert not any(n.startswith(("apps/", "taskhub_server/", "scheduler/")) for n in names)
            assert all(n.startswith(f"applications/{job}/") for n in names if n.startswith("applications/"))
            assert all(n.endswith(".py") or n in {"app.json", *config.get("resources", [])} for n in names)
            if job.startswith("feishu_kwai"):
                assert "domains/kwai_video/snapshots.py" in names
                assert not any(n.startswith(("kwaixiaodian/browser/", "taskhub_browser/")) for n in names)
    for path in (ROOT / "deploy" / "bundles").glob("*.json"):
        members = json.loads(path.read_text("utf8"))["apps"]
        assert members == {name: versions[name] for name in members}
        if path.stem == "all_applications":
            assert members == versions


@pytest.mark.parametrize("path", ["../secret.json", "a/.env", "pdd/shop_session.json", "pdd/data/../../a.sql"])
def test_invalid_resource_rejected(path):
    """拒绝穿越目录、设备凭据和未授权文件类型。"""
    from taskhub_sdk.__main__ import _resource_names

    with pytest.raises(ValueError):
        _resource_names({"resources": [path]})


def test_debug_uses_working_copy(tmp_path, monkeypatch):
    """即使设备只运行安装版，也要能单独调试工作副本，且禁止用别的任务文件启动它。"""
    from taskhub_sdk.__main__ import _debug
    from taskhub_sdk.jobfile import JobFileError
    from taskhub_sdk import registry
    from applications.feishu_query_records import main

    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.chdir(ROOT / "applications" / "feishu_query_records")
    monkeypatch.setattr(registry, "JOBS", {})
    monkeypatch.setattr("taskhub_core.envload.load_envs", Mock())
    monkeypatch.setattr(main, "run", Mock(return_value={"ok": True}))
    job_file = tmp_path / "task.local.json"
    job_file.write_text('{"job":"pdd_publish","payload":{}}')
    with pytest.raises(JobFileError):
        _debug(job_file)
    main.run.assert_not_called()
    job_file.write_text('{"job":"feishu_query_records","payload":{"filter":"demo"}}')
    assert _debug(job_file) == 0
    main.run.assert_called_once_with({"filter": "demo"})


def test_pdd_collector_needs_no_publish_modules(tmp_path):
    """在不提供发布模块、商品库和其他应用的目录中，验证采集的真实导入与空跑。"""
    for job in ("pdd_crawler", "pdd_daily_unit"):
        target = tmp_path / job
        package = _build(ROOT / "applications" / job / "app.json", tmp_path)
        with zipfile.ZipFile(package) as archive:
            assert not any(n.startswith(("pdd/publish/", "domains/product/")) for n in archive.namelist())
            archive.extractall(target)
        subprocess.run([sys.executable, "-Es", "-c", """
from pdd.session.prepare import _prepare_client
from pdd.session.task_account import _task_session_account
from domains.pdd_profit.job import run_collection_job
assert run_collection_job({})["status"] == "idle"
"""], cwd=target, check=True)


@pytest.mark.parametrize("installed", [True, False])
def test_single_dispatch_respects_installed_version(monkeypatch, tmp_path, installed):
    """即使未传 isolate 参数，也不能误跑同名源码，或把设备配置注入常驻父进程。"""
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path))
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "0" if installed else "1")
    # 安装版本必有清单。使用未声明 readiness 的旧包验证向后兼容。
    if installed:
        (tmp_path / "app.json").write_text('{"app_id":"example","version":"1.0.0","protocol_version":1}', "utf8")
    # 第二次选择将产生不同版本，互斥检查和执行必须共享第一次选择。
    select = Mock(side_effect=[tmp_path if installed else None, tmp_path / "new"])
    monkeypatch.setattr(runtime, "active_release", select)
    execute = Mock(return_value={"ok": True})
    monkeypatch.setattr(runtime, "execute_release", execute)
    source = Mock(side_effect=AssertionError("不应调用源码"))
    monkeypatch.setattr(worker, "run_job", source)
    monkeypatch.setattr(worker, "load_envs", source)
    hub = Mock()
    hub.ack_dispatch_task.return_value = {"status": "成功"}
    result = worker.process_one_dispatch(hub, {"task_id": "test", "run_id": "run", "job": "example",
                                              "payload": {}, "env_packages": ["example"]})
    assert result["ok"] is installed
    source.assert_not_called()
    assert execute.call_count == int(installed)
    select.assert_called_once_with("example")


@pytest.mark.parametrize("collector", ["pdd_crawler", "pdd_daily_unit"])
def test_collect_login_and_publish_do_not_share_active_browser(tmp_path, collector):
    """同机采集可能切换登录账号，必须与上架互斥，同时允许纯数据节点并行。"""
    conn = Database(tmp_path / "browser.sqlite").conn
    for job in (collector, "tmall_publish", "pdd_daily_plan"):
        store.create_dispatch_task(conn, job=job)
    conn.commit()
    assert store.take_dispatch_task(conn, device_id="device")["job"] == collector
    assert store.take_dispatch_task(conn, device_id="device")["job"] == "pdd_daily_plan"
    assert store.take_dispatch_task(conn, device_id="device") is None


def test_app_dependency_report_matches_build():
    """依赖表与真实安装内容同步，检查不依赖 dist 中留存的历史版本。"""
    from scripts.audit_app_dependencies import _report

    assert _report() == (ROOT / "applications" / "DEPENDENCIES.md").read_text("utf8")


@pytest.mark.parametrize("statement", ["from applications import other", "import scheduler.worker",
                                        "from taskhub_server.app import store", "from pdd.missing import demo"])
def test_foreign_imports_fail_before_deployment(tmp_path, statement):
    """延迟导入也会在业务分支触发，不能用仅加载入口的健康检查替代边界检查。"""
    from scripts.audit_app_dependencies import _check

    with zipfile.ZipFile(tmp_path / "example.zip", "w") as archive:
        archive.writestr("app.json", json.dumps({"entrypoint": "applications.example.main:run"}))
        archive.writestr("applications/example/main.py", "def run(payload):\n    " + statement)
        with pytest.raises(ValueError, match="main.py:2"):
            _check(archive, "example")


def test_sdk_lock_and_compact_roundtrip(tmp_path, monkeypatch):
    """用原安装流程核对还原的字节，并验证删除间接依赖时构建会中止。"""
    from taskhub_sdk.__main__ import _runtime_sources

    manifest = ROOT / "deploy/bundles/feishu_links.json"
    config = json.loads(manifest.read_text("utf8"))
    app = json.loads((ROOT / "applications/feishu_link_split/app.json").read_text("utf8"))
    del app["sdk_lock"]["taskhub-db"]
    with pytest.raises(ValueError, match="全部 SDK"):
        _runtime_sources(app)
    _bundle(manifest, tmp_path, compact=True)
    staged = []

    def stage(path):
        with zipfile.ZipFile(path) as archive:
            item = json.loads(archive.read("app.json"))
        job = item["app_id"]
        original = _build(ROOT / "applications" / job / "app.json", tmp_path)
        assert path.read_bytes() == original.read_bytes()
        staged.append(job)
        return job, item["version"]

    monkeypatch.setattr("taskhub_runtime.installer._stage", stage)
    monkeypatch.setattr("taskhub_runtime.installer._activate_group", Mock())
    _install(tmp_path / f"{config['app_id']}-{config['version']}.zip")
    assert staged == list(config["apps"])


def test_product_config_isolation(tmp_path, monkeypatch):
    """模拟旧设备迁移，部分配置不能从另一个租户补齐。"""
    from domains.product.settings import _FIELDS, product_settings
    import os as env_os  # 枚举环境变量名，避免本机真实配置干扰样例。

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    for key in list(env_os.environ):
        if key.startswith(("PRODUCT_FEISHU_", "DOUDIAN_FEISHU_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("FEISHU_QUERY_APP_TOKEN", "query")
    monkeypatch.setenv("FEISHU_QUERY_TABLE_ID", "query_table")
    for folder in ("doudian", "product"):
        (tmp_path / folder).mkdir()
    (tmp_path / "doudian/.env").write_text(
        "DOUDIAN_FEISHU_APP_TOKEN=legacy\nDOUDIAN_FEISHU_TABLE_ID=old\nPRIVATE_TEST_FIELD=hidden\n", "utf8")
    assert product_settings()["PRODUCT_TABLE"] == ""
    monkeypatch.setenv("DOUDIAN_FEISHU_TABLE_ID", "old")
    assert product_settings()["PRODUCT_TABLE"] == "old"
    assert product_settings(query=True)["APP_TOKEN"] == "query"
    path = tmp_path / "product/.env"
    path.write_text("PRODUCT_FEISHU_APP_TOKEN=sensitive_sample\n", "utf8")
    assert product_settings()["PRODUCT_TABLE"] == "old"
    monkeypatch.setenv("PRODUCT_FEISHU_APP_TOKEN", "sensitive_sample")
    with pytest.raises(ValueError) as raised:
        product_settings()
    assert "sensitive_sample" not in str(raised.value)
    monkeypatch.setenv("PRODUCT_FEISHU_PRODUCT_TABLE", "new")
    assert product_settings(query=True)["PRODUCT_TABLE"] == "new"
    assert set(product_settings()) == set(_FIELDS)
    assert "PRIVATE_TEST_FIELD" not in env_os.environ


def test_review_rule_and_trial_validation(monkeypatch):
    """错误的试跑参数禁止启动，审核节点和等待时间使用同一份声明。"""
    from datetime import datetime, timedelta  # 模拟确定的完成时间，无需真实等待。
    from taskhub_contracts.publishing import PUBLISH_FLOWS, _validate_flows

    job = "doudian_publish"
    rule = PUBLISH_FLOWS[job]
    for changed in ({"trial": {}}, {"formal": {"submit_mode": "formal"},
                                    "trial": {"submit_mode": "warehouse_draft"}}, {"review": job}, {"delay_seconds": 0},
                    {"formal": {"do_submit": True, "submit_mode": "formal"},
                     "trial": {"do_submit": False, "submit_mode": "formal"}}):
        with pytest.raises(ValueError):
            _validate_flows({job: {**rule, **changed}})
    monkeypatch.setitem(rule, "delay_seconds", 71)
    monkeypatch.setitem(rule, "review", "sample_check")
    row = dict(job=job, consumer="sample", priority=1, shop_key="shop", account_name="sample")
    now = datetime(2026, 1, 1)
    task = store._review_downstream_config(row, {}, {"product_id": "123"}, now)["task"]
    assert task["job"] == "sample_check"
    assert task["schedule_expr"] == store.format_iso(now + timedelta(seconds=71))


def test_no_legacy_app_tree():
    """只有独立应用可以携带业务入口和任务示例，发布后不需要旧目录。"""
    from taskhub_sdk.jobfile import load_job_file

    # 恩零保留旧命令和导入路径，但业务实现必须全部由独立应用持有。
    for name in ("bianjie", "doudian", "kwaixiaodian", "tmall", "pdd", "douyin_leimu"):
        # 允许旧设备保留本机状态，但禁止仓库再次出现双份业务源码。
        assert not list((ROOT / name).rglob("*.py"))
        assert not (ROOT / (name + ".py")).exists()
    # 旧设备可保留历史配置，但不允许出现第二份可执行入口或任务模板。
    assert not list((ROOT / "apps").rglob("*.py"))
    assert not list((ROOT / "apps").rglob("*.example.json"))
    for path in (ROOT / "applications").glob("*/app.json"):
        spec = json.loads(path.read_text("utf8"))
        assert not (path.parent / "apps").exists()
        for name in spec.get("development_files", []):
            assert (path.parent / name).is_file()
            if name.startswith("jobs/"):
                assert load_job_file(path.parent / name)["job"] == spec["app_id"]


def test_cli_source_and_installed_only(tmp_path, monkeypatch, capsys):
    """用本地桩覆盖两种命令形态，安装限定模式禁止自动执行源码。"""
    from taskhub_sdk import registry
    from taskhub_sdk.__main__ import _main

    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path / "worker"))
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.delenv("TASKHUB_INSTALLED_ONLY", raising=False)
    monkeypatch.setenv("APP_LOG_DIR", str(tmp_path / "logs"))
    sample = Mock(return_value={"ok": True, "token": "private-sample"})
    monkeypatch.setitem(registry.JOBS, "sample_task", sample)
    file = tmp_path / "sample.json"
    file.write_text('{"job":"sample_task","value":7}', "utf8")
    # 只有内存回调、没有独立工程时必须停止，不能借用宿主环境执行。
    assert _main([str(file)]) != 0
    sample.assert_not_called()
    from taskhub_sdk import local
    monkeypatch.setattr(local, "_run_source", lambda job, payload, packages: sample(payload))
    assert _main([str(file)]) == 0
    sample.assert_called_once_with({"value": 7})
    assert "private-sample" not in capsys.readouterr().out
    assert _main(["run", "sample_task", "--payload", '{"value":8}']) == 0
    sample.assert_called_with({"value": 8})
    with pytest.raises(SystemExit):
        _main(["run", str(file), "--dry-run"])
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    assert _main(["run", str(file)]) != 0
    assert sample.call_count == 2


@pytest.mark.parametrize("name", ["feishu", "feishu_kwai"])
def test_legacy_config_alias(tmp_path, monkeypatch, name):
    """新旧目录均不能通过兼容参数向进程注入配置。"""
    from taskhub_core.envload import load_envs

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    old, current = tmp_path / "apps" / name, tmp_path / "config" / name
    for folder in (old, current):
        folder.mkdir(parents=True)
    (old / ".env").write_text("# legacy", "utf8")
    assert load_envs("config/" + name) == []
    (current / ".env").write_text("# current", "utf8")
    assert load_envs("apps/" + name) == []


def test_parallel_sdk_export(tmp_path):
    """不同应用并行导出时必须共用同一 wheel，同版本的不同内容仍然拒绝覆盖。"""
    from concurrent.futures import ThreadPoolExecutor  # 用独立写入者复现同时首次构建。
    from taskhub_sdk.sdks import _wheel

    spec = {"name": "taskhub-test", "version": "1.0.0", "requires": {}, "dependencies": []}
    source = tmp_path / "source.py"
    source.write_text("value = 1", "utf8")
    files = {"sample/source.py": source}
    with ThreadPoolExecutor(8) as pool:
        wheels = list(pool.map(lambda _: _wheel(spec, files, tmp_path), range(16)))
    assert len(set(wheels)) == 1
    source.write_text("value = 2", "utf8")
    with pytest.raises(ValueError, match="升级版本"):
        _wheel(spec, files, tmp_path)
    with zipfile.ZipFile(wheels[0]) as wheel:
        assert wheel.read("sample/source.py") == b"value = 1"


@pytest.mark.parametrize(("source", "target"), [
    ("common/example.py", "domains.product"),
    ("common/example.py", "tmall.session"),
    ("domains/product/load.py", "applications.feishu_prepare_product"),
    ("doudian/publish/product.py", "applications.doudian_publish.src.workflow"),
    ("tmall/publish/schema.py", "domains.product.settings"),
    ("common/example.py", "platforms.pdd.client"),
    ("pdd/publish/pipeline.py", "doudian.publish"),
])
def test_forbidden_sdk_imports(source, target):
    """即使多个模块碰巧出现在同一个安装包里，也必须保持依赖方向。"""
    from scripts.audit_app_dependencies import _check_direction

    with pytest.raises(ValueError, match="禁止跨层引用"):
        _check_direction(source, 1, target)


def test_publish_workflow_owned_by_application():
    """旧平台入口若重新导入应用，会让只安装审核模块的设备依赖上架应用。"""
    import doudian
    from domains.doudian_publishing import auto
    from applications.doudian_publish.src import workflow

    for name in ("publish_from_task_params", "publish_one_record"):
        assert getattr(workflow, name).__module__ == workflow.__name__
        # 顶层旧入口可按需转发，独立平台 SDK 和共享回执模块都不能携带上架逻辑。
        assert not hasattr(doudian._api, name)
        if name != "publish_from_task_params":
            assert getattr(doudian, name) is getattr(workflow, name)
        assert not hasattr(auto, name)


def test_platform_cli_rejects_removed_jobs():
    """旧上架命令必须在参数解析阶段停止，避免登录或调用平台。"""
    from doudian.cli import build_parser as doudian_parser
    from pdd.cli import build_parser as pdd_parser
    for parser, args in [(doudian_parser(), ["product", "publish"]),
                         (doudian_parser(), ["publish-auto"]), (pdd_parser(), ["publish", "run"])]:
        with pytest.raises(SystemExit) as error:
            parser.parse_args(args)
        assert error.value.code == 2



@pytest.mark.parametrize("module", ["applications.other.main", "scheduler.worker", "domains.missing"])
def test_audit_rejects_stale_worker_checks(tmp_path, module):
    """迁移后旧自检路径只能在主仓库导入，独立安装前应直接报错。"""
    from scripts.audit_app_dependencies import _check

    with zipfile.ZipFile(tmp_path / "sample.zip", "w") as archive:
        archive.writestr("applications/sample/main.py", "")
        archive.writestr("app.json", json.dumps({
            "entrypoint": "applications.sample.main:run", "checks": [module],
        }))
        with pytest.raises(ValueError, match="自检模块"):
            _check(archive, "sample")


@pytest.mark.parametrize(("job", "owned", "retired"), [
    ("doudian_publish", "pipeline", "doudian/publish/pipeline.py"),
    ("pdd_publish", "pipeline", "pdd/publish/pipeline.py"),
    ("tmall_publish", "feishu_map", "tmall/publish/feishu_map.py"),
    ("tmall_publish", "feishu_writeback", "tmall/publish/feishu_writeback.py"),
    ("bianjie_goods_overview", "repository", "bianjie/collect/repository.py"),
])
def test_application_owns_flow(tmp_path, job, owned, retired):
    """应用内只交付一份实现，防止开发者改了源码却从旧 SDK 运行同名流程。"""
    with zipfile.ZipFile(_build(ROOT / "applications" / job / "app.json", tmp_path)) as archive:
        assert f"applications/{job}/src/{owned}.py" in archive.namelist()
        assert retired not in archive.namelist()
        if job == "pdd_publish":
            assert {"pdd/queue.py", "applications/pdd_publish/src/queue.py"}.isdisjoint(archive.namelist())


def test_review_archive_has_no_submission_flow(tmp_path):
    """只解压审核包，在干净子进程中加载审核入口，确认没有加载上架应用的必要。"""
    job = "doudian_publish_check"
    target = tmp_path / "isolated"
    with zipfile.ZipFile(_build(ROOT / "applications" / job / "app.json", tmp_path)) as archive:
        assert "domains/doudian_publishing/auto.py" in archive.namelist()
        assert "doudian/publish/pipeline.py" not in archive.namelist()
        assert "doudian/publish/_browser_publish.py" not in archive.namelist()
        assert not any(n.startswith("applications/doudian_publish/") for n in archive.namelist())
        archive.extractall(target)
    subprocess.run([sys.executable, "-Es", "-c", """
from applications.doudian_publish_check.main import run
import doudian
assert callable(run) and not hasattr(doudian, "publish_product")
"""], cwd=target, check=True)


def test_platform_sources_and_device_roots(tmp_path, monkeypatch):
    """主仓库按原名加载平台源码，设备状态不能跟随 SDK 安装位置发生变化。"""
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    subprocess.run([sys.executable, "-Es", "-c", """
from pathlib import Path
import os
import bianjie.client, doudian.client, kwaixiaodian.client, pdd.client, tmall.client
from bianjie.device.store import DEFAULT_DEVICES_PATH
from pdd.session.store import DEFAULT_SESSION_DIR
root = Path(os.environ["TASKHUB_RUNTIME_ROOT"])
assert DEFAULT_DEVICES_PATH == root / "runtime/bianjie/.bianjie_devices.json"
assert DEFAULT_SESSION_DIR == root / "runtime/pdd/.pdd_sessions"
for module in (bianjie.client, doudian.client, kwaixiaodian.client, pdd.client, tmall.client):
    assert Path(module.__file__).resolve().is_relative_to(Path.cwd() / "sdks")
"""], cwd=ROOT, check=True)


@pytest.mark.parametrize("platform", ["doudian", "pdd", "tmall", "kwaixiaodian", "bianjie"])
def test_device_layout_legacy_and_current(tmp_path, monkeypatch, platform):
    """保留老设备会话路径，但忽略平台共享配置。"""
    from taskhub_core.envload import load_envs, platform_state_dir

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    legacy = tmp_path / platform
    config = tmp_path / "config" / platform
    state = tmp_path / "runtime" / platform
    # 旧设备会保留配置、素材和文档目录，不能存在第二套可导入的平台实现。
    assert not (ROOT / platform / "__init__.py").exists()
    assert not (ROOT / platform / "client.py").exists()
    assert platform_state_dir(platform) == state
    legacy.mkdir()
    (legacy / ".env").touch()
    (legacy / f".{platform}_session.json").touch()
    assert platform_state_dir(platform) == legacy
    assert load_envs(platform) == []
    config.mkdir(parents=True)
    (config / ".env").touch()
    state.mkdir(parents=True)
    assert load_envs(platform) == []
    assert platform_state_dir(platform) == state


def test_product_config_precedence(tmp_path, monkeypatch):
    """商品查询与 Worker 心跳都应优先采用新配置，不能用旧表字段补齐新表。"""
    from domains.product.settings import product_settings, _FIELDS
    from taskhub_sdk.split_env import _split_ready

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    for field in _FIELDS:
        monkeypatch.delenv("PRODUCT_FEISHU_" + field, raising=False)
    monkeypatch.delenv("FEISHU_LINK_APP_TOKEN", raising=False)
    for key in ("MYSQL_COLLECTION_DATABASE", "MYSQL_HOST", "MYSQL_USER", "FEISHU_APP_ID",
                "FEISHU_APP_SECRET", "TASKHUB_TOKEN"):
        monkeypatch.setenv(key, "sample")
    for folder in ("product", "config/product"):
        directory = tmp_path / folder
        directory.mkdir(parents=True)
        path = directory / ".env"
        path.write_text("PRODUCT_FEISHU_APP_TOKEN=test\nPRODUCT_FEISHU_PRODUCT_TABLE=" + folder, "utf8")
        assert product_settings()["PRODUCT_TABLE"] != folder
    monkeypatch.setenv("PRODUCT_FEISHU_APP_TOKEN", "test")
    monkeypatch.setenv("PRODUCT_FEISHU_PRODUCT_TABLE", "own")
    assert product_settings()["PRODUCT_TABLE"] == "own"
    assert _split_ready()
    monkeypatch.delenv("PRODUCT_FEISHU_PRODUCT_TABLE")
    path.write_text("PRODUCT_FEISHU_APP_TOKEN=test", "utf8")
    assert not _split_ready()
    with pytest.raises(ValueError):
        product_settings()


def test_scaffold_is_independent(tmp_path, monkeypatch):
    """模拟一台空设备，只使用新应用自身的声明完成构建、发现和浏览器互斥。"""
    from scripts.create_app import _create
    from scripts.audit_app_dependencies import _check
    from taskhub_sdk.__main__ import _export

    (tmp_path / "sdks/core").mkdir(parents=True)
    (tmp_path / "applications").mkdir()
    shutil.copy(ROOT / "sdks/core/sdk.json", tmp_path / "sdks/core")
    project = _create(tmp_path, "review_probe", browser=True)
    with pytest.raises(FileExistsError):
        _create(tmp_path, "review_probe")
    for invalid in ("../test", "con", "class", "Bad"):
        with pytest.raises(ValueError):
            _create(tmp_path, invalid)
    with zipfile.ZipFile(_build(project / "app.json", tmp_path)) as archive:
        _check(archive, "review_probe")
        # 设备执行包不能携带开发工具，但仍需具备运行与安装能力。
        assert "taskhub_sdk/installer.py" in archive.namelist()
        assert not any(name.startswith("enling_adk/") for name in archive.namelist())
        archive.extractall(tmp_path / "release")
    _export(project / "app.json", tmp_path)
    with zipfile.ZipFile(tmp_path / "review_probe-1.0.0-dev.zip") as dev:
        assert "review_probe/jobs/example.json" in dev.namelist()
        # 开发者应当能在没有宿主仓库的环境继续调试、构建应用。
        from io import BytesIO  # 在内存中读取嵌套 wheel，避免污染本机安装路径。
        core = next(name for name in dev.namelist() if name.endswith(".whl") and "taskhub_devtools" in name)
        with zipfile.ZipFile(BytesIO(dev.read(core))) as wheel:
            assert {"enling_adk/builder.py", "enling_adk/debugger.py"} <= set(wheel.namelist())
        assert json.loads(dev.read("review_probe/form.json")) == {"fields": []}
    # 子进程只从临时解压目录加载业务代码，防止本仓库中未打包的模块掩盖问题。
    subprocess.run([sys.executable, "-I", "-c",
                    "import sys;sys.path.insert(0,'.');from applications.review_probe.main import run;"
                    "assert run({'value':1})['data']['value']==2;"
                    "assert run({'value':True})['ok'] is False"], cwd=tmp_path / "release", check=True)
    monkeypatch.setattr(runtime, "active_release", lambda job: tmp_path / "release")
    monkeypatch.setattr(runtime, "available_jobs", lambda jobs: (["review_probe"], {"review_probe": "1.0.0"}))
    hub = Mock()
    heartbeat.send_heartbeats(hub, "device")
    meta = hub.heartbeat_rpa.call_args.kwargs["meta"]
    assert meta["browser_jobs"] == ["review_probe"]
    with worker._local_slot("review_probe", "demo", Mock()):
        assert "automation_chrome" in worker._local_resources
    assert "automation_chrome" not in worker._local_resources


def test_browser_slots_follow_device_manifest(tmp_path):
    """同机的浏览器任务要互斥，普通任务和另一设备不受阻塞。"""
    conn = Database(tmp_path / "browser.sqlite").conn
    jobs = ["first_browser", "second_browser", "ordinary"]
    for job in jobs:
        store.create_dispatch_task(conn, job=job)
    catalog.heartbeat_rpa(conn, "local", meta={"installed_jobs": jobs, "browser_jobs": jobs[:2]})
    catalog.heartbeat_rpa(conn, "other", meta={"installed_jobs": jobs, "browser_jobs": jobs[:2]})
    conn.commit()
    first = store.take_dispatch_task(conn, device_id="local")["job"]
    assert first in jobs[:2]
    assert store.take_dispatch_task(conn, device_id="local")["job"] == "ordinary"
    assert store.take_dispatch_task(conn, device_id="local") is None
    assert store.take_dispatch_task(conn, device_id="other")["job"] in set(jobs[:2]) - {first}
    assert "doudian_publish" in store._device_browser_jobs({"browser_jobs": []})
    assert "unknown" not in store._device_browser_jobs({"installed_jobs": jobs, "browser_jobs": ["unknown", {}]})


@pytest.mark.parametrize("job,extra", [
    ("doudian_publish", {}),
    ("pdd_publish", {"dry_run": True}),
    ("tmall_publish", {"submit_mode": "warehouse_draft"}),
])
def test_trial_cli_preserves_submission_guards(tmp_path, monkeypatch, job, extra):
    """拦截真正的业务入口，核对原 CLI 的完整试跑参数，避免测试触发真实上架。"""
    from taskhub_sdk import local
    from taskhub_sdk.__main__ import _main

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path / "worker"))
    run = Mock(return_value={"ok": True})
    monkeypatch.setattr(local, "_run_source", lambda key, data, packages: run(key, data))
    assert _main(["run", job, "--record-id", "recExample", "--dry-run"]) == 0
    run.assert_called_once_with(job, {
        "record_id": "recExample", "mode": "once", "cdp_url": None, "shop": None, "consumer": None,
        "do_submit": False, "update_feishu": False, "write_db": False, **extra,
    })
    with pytest.raises(SystemExit):
        _main(["run", "unregistered_example", "--dry-run"])
    assert run.call_count == 1


def test_installed_trial_pins_release_and_rejects_unsafe_flags(tmp_path, monkeypatch):
    """切换指针不能让另一版本接收本次参数。未声明、正式提交或放开写回均禁止试跑。"""
    from taskhub_sdk import local
    from taskhub_sdk.__main__ import _main

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    release = tmp_path / "installed"
    release.mkdir()
    select = Mock(side_effect=[release, None])
    execute = Mock(return_value={"ok": True})
    monkeypatch.setattr(local, "active_release", select)
    monkeypatch.setattr(local, "execute_release", execute)
    config = {"app_id": "trial_demo", "trial": {"dry_run": True}}
    (release / "app.json").write_text(json.dumps(config), "utf8")
    assert _main(["run", "trial_demo", "--dry-run", "--record-id", "recExample"]) == 0
    select.assert_called_once_with("trial_demo")
    selected, payload = execute.call_args.args
    assert selected == release and payload["dry_run"] is True
    assert payload["do_submit"] is payload["write_db"] is payload["update_feishu"] is False
    monkeypatch.setattr(local, "active_release", lambda job: release)
    for flags in ({}, {"trial": None}, {"trial": {}}, {"trial": {"dry_run": 1}},
                  {"trial": {"submit_mode": "formal"}}, {"trial": {"do_submit": True}},
                  {"trial": {"dry_run": True, "write_db": True}}):
        (release / "app.json").write_text(json.dumps({"app_id": "trial_demo", **flags}), "utf8")
        with pytest.raises(SystemExit):
            _main(["run", "trial_demo", "--dry-run"])
    assert execute.call_count == 1


def test_readiness_is_local_and_recovers_without_restart(tmp_path, monkeypatch):
    """已安装任务缺配置、配置损坏或路径越界时隔离该任务，不影响其他任务或泄露变量。"""
    from taskhub_sdk.policies import _ready

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.delenv("DEMO_REQUIRED", raising=False)
    jobs = ["demo", "other"]
    monkeypatch.setattr(runtime, "available_jobs", lambda source: (jobs, dict.fromkeys(jobs, "1.0.0")))
    monkeypatch.setattr(runtime, "active_release", lambda job: tmp_path / job)
    for job in jobs:
        (tmp_path / job).mkdir()
        (tmp_path / job / "app.json").write_text(json.dumps({"app_id": job}), "utf8")
    file = tmp_path / "demo/app.json"
    config = {"app_id": "demo", "entrypoint": "demo:run", "version": "1.0.0", "readiness": { "required": ["DEMO_REQUIRED"]}}
    file.write_text(json.dumps(config), "utf8")
    hub = Mock()
    def report():
        heartbeat.send_heartbeats(hub, "device")
        meta = hub.heartbeat_rpa.call_args.kwargs["meta"]
        assert "DEMO_REQUIRED" not in str(meta) and "test-value" not in str(meta)
        return meta

    meta = report()
    assert meta["installed_jobs"] == ["other"] and meta["unready_jobs"] == ["demo"]
    assert meta["app_versions"]["demo"] == "1.0.0"
    with pytest.raises(RuntimeError, match="未就绪"):
        worker._run_isolated_job(hub, "demo", {}, "task", "run", None, Mock())
    folder = tmp_path / "runtime/applications/demo"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("DEMO_REQUIRED=test-value", "utf8")
    assert report()["installed_jobs"] == jobs
    file.write_text("{", "utf8")
    assert report()["installed_jobs"] == ["other"]
    assert not _ready({"app_id": "demo", "readiness": {"required": ["DEMO_REQUIRED"], "packages": ["../demo"]}})


def test_unready_dispatch_filter(tmp_path):
    """设备即使同时上报安装和缺配置，网关仍优先阻止未就绪任务，允许其他设备领走。"""
    conn = Database(tmp_path / "ready-filter.sqlite").conn
    for job in ("demo", "other"):
        store.create_dispatch_task(conn, job=job)
    catalog.heartbeat_rpa(conn, "a", meta={"installed_jobs": ["demo", "other"], "unready_jobs": ["demo"]})
    catalog.heartbeat_rpa(conn, "b", meta={"installed_jobs": ["demo"]})
    conn.commit()
    assert store.take_dispatch_task(conn, device_id="a")["job"] == "other"
    assert store.take_dispatch_task(conn, device_id="a") is None
    assert store.take_dispatch_task(conn, device_id="b")["job"] == "demo"


def test_legacy_guards_and_trial_default():
    """旧包回退与新清单采用相同的提交保护，新应用不会因省略记录编号进入队列循环。"""
    from taskhub_sdk.policies import _trial, _readiness

    for job in ("pdd_publish", "doudian_publish", "tmall_publish"):
        config = json.loads((ROOT / "applications" / job / "app.json").read_text("utf8"))
        assert _trial(config) == _trial({"app_id": job})
    with pytest.raises(ValueError):
        _trial({"app_id": "pdd_publish", "trial": {"do_submit": False}})
    with pytest.raises(ValueError):
        _readiness({"app_id": "feishu_link_split", "readiness": {"required": ["DEMO"]}})
    assert _trial({"app_id": "example", "trial": {"dry_run": True}})["mode"] == "once"


@pytest.mark.parametrize("result", [None, {}, {"ok": "false"}, {"ok": 1}, {"error": "失败"}])
def test_invalid_receipt_blocks_downstream(result):
    """错误回执不能被解释为成功，避免上游状态未知时启动下游写入。"""
    from taskhub_sdk.registry import _checked_result

    with pytest.raises(ValueError, match="布尔"):
        _checked_result(result)
    assert not worker._job_ok(result)


def test_receipt_preserves_business_fields():
    """旧应用的顶层字段需要原样交付，下游仍可按旧契约读取。"""
    from taskhub_sdk.registry import _checked_result

    for flag in (True, False):
        receipt = {"ok": flag, "report": {"count": 1}}
        assert _checked_result(receipt) is receipt
        assert worker._job_ok(receipt) is flag
    with pytest.raises(ValueError):
        _checked_result({"ok": True, "data": float("nan")})


def test_cli_requires_explicit_input(monkeypatch):
    """只给名称时不允许隐式消费旧商品队列。"""
    from taskhub_sdk import __main__ as cli

    run = Mock()
    from taskhub_sdk import local
    monkeypatch.setattr(local, "run_job", run)
    with pytest.raises(SystemExit) as exc:
        cli._main(["run", "review_probe"])
    assert exc.value.code == 2
    run.assert_not_called()


def test_cli_signed_application_versions(monkeypatch, capsys):
    """签名应用复用安装器提供的版本，独立 SDK 缺少安装器也应能列出普通应用。"""
    from taskhub_sdk import registry, __main__ as cli

    monkeypatch.setattr(cli, "installed_versions", lambda: {"demo": "1.0.0"})
    signed = Mock()
    signed.installed.return_value = {"plugin_demo": "1.0.1"}
    for backend in (signed, None):
        monkeypatch.setattr(registry, "_plugins", lambda: backend)
        assert cli._main(["list", "--installed"]) == 0
        expected = {"demo": "1.0.0"}
        if backend:
            expected.update(signed.installed.return_value)
        assert json.loads(capsys.readouterr().out) == expected
