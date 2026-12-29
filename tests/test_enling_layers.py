"""回归恩零与模块化应用共存时的版本选择、旧入口和调度权限。"""
from pathlib import Path  # 定位 SDK 创建的测试文件。
import subprocess  # 用独立解释器排除已缓存的业务模块。
import sys  # 与当前测试进程使用相同解释器。

import pytest  # 模拟本机安装根目录与任务回调。
from taskhub_sdk import local, registry, runtime
from taskhub_sdk.__main__ import _identity
from taskhub_server.app import catalog, store
from taskhub_server.app.db import Database


def test_legacy_entries_and_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path))
    monkeypatch.delenv("TASKHUB_INSTALLED_ONLY", raising=False)
    subprocess.run([sys.executable, "-Es", "-c", """
import sys  # 通过已加载模块检查清单发现阶段的延迟加载。
from taskhub_sdk import registry, local
assert local.JOBS is registry.JOBS
assert "feishu_query_records" in local.list_jobs()
assert "apps" not in sys.modules
assert not any(name.startswith(("applications.", "domains.", "doudian.", "pdd.")) for name in sys.modules)
from applications.feishu_query_records import main as query_records
assert callable(local.get_job("feishu_query_records")) and local.get_job("feishu_query_records") is not query_records.run
from doudian import publish_one_record
from pdd.publish import PublishOptions
from tmall.publish import map_prepare_to_publish
assert callable(publish_one_record) and callable(PublishOptions) and callable(map_prepare_to_publish)
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_plugin_namespace_and_installed_only(tmp_path, monkeypatch):
    # 独立应用不能遮蔽同名插件。仅安装模式也不能回退执行工作区中的应用。
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path))
    name = "plugin_order_summary"
    with pytest.raises(ValueError):
        _identity({"app_id": name, "version": "1.0.0", "protocol_version": 1})
    (tmp_path / name).mkdir()
    (tmp_path / name / "current").write_text("1.0.0", "ascii")
    assert runtime.active_release(name) is None
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    with pytest.raises(registry.JobRegistryError):
        local.get_job("feishu_query_records")


def test_modular_plugin_routing(tmp_path, monkeypatch):
    # 设备能力与服务端安装回执需要同时满足。过期回执不能通过伪造心跳恢复。
    from taskhub_server.app.routers import plugins
    db = Database(tmp_path / "test.db")
    conn = db.conn
    name = "plugin_order_summary"
    try:
        store.create_dispatch_task(conn, job=name, payload={"_plugin_version": "1.1.0"})
        store.create_dispatch_task(conn, job="demo")
        catalog.heartbeat_rpa(conn, "test", meta={"installed_jobs": [name, "demo"]})
        conn.commit()
        monkeypatch.setattr(plugins, "ready", lambda device: [])
        assert store.take_dispatch_task(conn, device_id="test", plugins_only=True) is None
        assert store.take_dispatch_task(conn, device_id="test")["job"] == "demo"
        monkeypatch.setattr(plugins, "ready", lambda device: [{"id": name, "version": "1.1.0"}])
        assert store.take_dispatch_task(conn, device_id="test", plugins_only=True)["job"] == name
    finally:
        db.close()



def test_system_does_not_import_business_sources():
    """阻止后续再次把具体应用、平台依赖或插件标识写入宿主运行代码。"""
    from scripts.audit_app_dependencies import _check_hosts
    _check_hosts()


def test_package_precedence(tmp_path, monkeypatch):
    """业务包空值覆盖进程旧值，旧配置别名不能绕过忽略规则。"""
    from taskhub_core.envload import load_envs_for_job
    from taskhub_sdk.policies import _ready
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("DEMO_REQUIRED", "old")
    folder = tmp_path / "runtime/applications/demo"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("DEMO_REQUIRED=", encoding="utf8")
    config = {"app_id": "demo", "version": "1.0.0", "entrypoint": "demo:run",
              "ignore_legacy_env_packages": ["doudian"], "readiness": {"required": ["DEMO_REQUIRED"]}}
    assert not _ready(config)
    assert load_envs_for_job(["config/doudian"]) == []
    (folder / ".env").write_text("DEMO_REQUIRED=local", "utf8")
    assert _ready(config)


def test_worker_archive_without_business(tmp_path, monkeypatch):
    """独立解压后必须能启动 SDK 和调度器，且新设备清单为空。"""
    from zipfile import ZipFile  # 检查交付文件，而非工作区的模块搜索路径。
    from scripts.build_worker import _build

    with ZipFile(_build(tmp_path)) as archive:
        for name in archive.namelist():
            assert name.split("/")[0] in {"taskhub_core", "taskhub_gateway", "taskhub_contracts", "scheduler", "taskhub_sdk", "taskhub_runtime",
                                          "deploy", "enling_plugins.py", "enling_runtime.py"}
            assert not name.endswith(".env")
        archive.extractall(tmp_path)
    # 不设置设备同步开关和公钥，发行版仍必须拒绝未签名包。
    import enling_plugins
    unsigned = enling_plugins.build(Path(__file__).resolve().parents[1] / "applications/order_summary", tmp_path)
    monkeypatch.delenv("ENLING_PLUGIN_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("ENLING_PLUGIN_SYNC", raising=False)
    subprocess.run([sys.executable, "-Es", "-c", """
import enling_runtime, sys
try:
    enling_runtime.verify(sys.argv[1])
except ValueError:
    sys.exit(0)
sys.exit(1)
""", str(unsigned)], cwd=tmp_path, check=True)
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path / "versions"))
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "plugins"))
    subprocess.run([sys.executable, "-Es", "-c",
                    "from scheduler import worker; from taskhub_sdk.local import list_jobs; assert not list_jobs()"],
                   cwd=tmp_path, check=True)


@pytest.mark.parametrize(("folder", "source"), [
    ("sdks/runtime/src/taskhub_sdk", "from platforms import tmall"),
    ("scheduler", "import_module('applications.demo')"),
    ("applications/demo", "from taskhub_server import app"),
    ("applications/demo", "import taskhub_core.envload"),
])
def test_host_and_plugin_boundaries(tmp_path, monkeypatch, folder, source):
    """用临时源码模拟反向导入，确保缺少真实业务包时也能识别错误。"""
    from scripts import audit_app_dependencies as audit
    monkeypatch.setattr(audit, "_ROOT", tmp_path)
    for name in ("enling_plugins", "enling_runtime", "scripts/build_lite", "scripts/build_server",
                 "scripts/build_worker", "scripts/lite_executor"):
        file = tmp_path / (name + ".py")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    target = tmp_path / folder / "bad.py"
    target.parent.mkdir(parents=True)
    if folder.startswith("applications/"):
        target.with_name("app.json").write_text('{"app_id":"plugin_demo","delivery":"signed"}', "utf8")
    target.write_text(source, encoding="utf8")
    with pytest.raises(ValueError, match="禁止跨层引用"):
        audit._check_hosts()


def test_legacy_platform_commands(tmp_path):
    """旧命令在隔离的设备根下显示帮助，不能创建旧业务目录或执行实际采集。"""
    import os  # 只给子进程指定空设备根，避免读取本机业务配置。
    root = Path(__file__).resolve().parents[1]
    for name in ("douyin_leimu", "taskhub_sdk"):
        subprocess.run([sys.executable, "-Es", "-m", name, "--help"], check=True, cwd=root,
                       env={**os.environ, "TASKHUB_RUNTIME_ROOT": str(tmp_path)}, capture_output=True)
    assert not (tmp_path / "doudian").exists()
    assert not (tmp_path / "pdd").exists()


def test_single_task_entry(tmp_path, monkeypatch):
    """从清单发现并执行离线采集样例，旧任务命令应拒绝执行，避免绕过 SDK。"""
    import json  # 核对离线样例，禁止测试意外访问真实店铺。
    root = Path(__file__).resolve().parents[1]
    sample = root / "applications/pdd_crawler/jobs/preview.example.json"
    assert json.loads(sample.read_text("utf8"))["payload"]["dry_run"] is True
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path / "versions"))
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.delenv("TASKHUB_INSTALLED_ONLY", raising=False)
    result = subprocess.run([sys.executable, "-m", "taskhub_sdk", "run", str(sample)],
                            cwd=root, capture_output=True, check=True)
    assert json.loads(result.stdout)["ok"] is True
    for name in ("applications.pdd_crawler.main", "applications.pdd_publish.main",
                 "applications.pdd_publish.src.workflow", "applications.doudian_publish.main"):
        old = subprocess.run([sys.executable, "-m", name, "--help"], cwd=root, capture_output=True)
        assert old.returncode != 0 and b"taskhub_sdk run" in old.stderr


def test_duplicate_app_cli_rejected(tmp_path):
    """清单回调以外再提供直接执行分支会绕过版本选择，即使它位于 src 内也应拒绝。"""
    from scripts.audit_app_dependencies import _check_entry
    config = {"app_id": "demo", "entrypoint": "applications.demo.main:run",
              "project_sources": ["src/alternate.py"]}
    source = tmp_path / "src/alternate.py"
    source.parent.mkdir()
    source.write_text('if __name__ == "__main__": run({})', encoding="utf8")
    with pytest.raises(ValueError, match="另设执行入口"):
        _check_entry(tmp_path / "app.json", config)
