"""插件隔离回归。只使用临时目录、合成数据和进程内替身，不连接业务系统。"""
import json  # 构造无业务含义的示例插件清单与本机授权文件。
from pathlib import Path  # 定位仓库中的打包样例。
import shutil  # 在临时目录中模拟组件版本漂移。
from zipfile import ZipFile  # 对归档实际内容做白名单检查。
import pytest  # 临时替换凭据和离线依赖位置。
import enling_plugins as pkg

ROOT = Path(__file__).resolve().parents[1]


def test_new_plugin_default_deny_and_explicit_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "installed"))
    monkeypatch.setenv("ENLING_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setenv("ENLING_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("TASKHUB_TOKEN", "private-test-marker")
    source = tmp_path / "sample"
    source.mkdir()
    meta = dict(id="plugin_example", api=1, entry="main:run", version="1.0.0", resources=["media"])
    (source / "manifest.json").write_text(json.dumps(meta), "utf8")
    (source / "main.py").write_text(
        "import os\ndef run(ctx):\n    return {'ok':True, 'keys': sorted(k for k in os.environ "
        "if k.startswith(('ENLING_', 'TASKHUB_')))}\n", "utf8")
    pack = pkg.build(source, tmp_path)
    pkg.install(str(pack), pkg.digest(pack.read_bytes()))
    name = meta["id"]
    assert pkg.execute(name, {"resources": ["reports"]})["keys"] == []
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({name: {"allow": ["media", "reports"]}}), "utf8")
    monkeypatch.setenv("ENLING_PLUGIN_POLICY", str(policy))
    assert pkg.execute(name, {})["keys"] == ["ENLING_MEDIA_ROOT"]
    for field, value in (("resources", ["TASKHUB_TOKEN"]), ("libraries", ["../bad"]), ("libraries", ["unknown"])):
        (source / "manifest.json").write_text(json.dumps({**meta, field: value}), "utf8")
        with pytest.raises(ValueError):
            pkg.build(source, tmp_path / "bad")


def test_legacy_permission_is_version_bound(monkeypatch, tmp_path):
    monkeypatch.delenv("ENLING_PLUGIN_POLICY", raising=False)
    monkeypatch.setenv("ENLING_MEDIA_ROOT", str(tmp_path))
    old = dict(id="plugin_tmall_image_check", version="1.1.0")
    assert pkg._resource_env(old) == {"ENLING_MEDIA_ROOT": str(tmp_path.resolve())}
    assert pkg._resource_env({**old, "resources": []}) == {}
    assert pkg._resource_env({**old, "version": "2.0.0"}) == {}


def test_report_parser_pack_is_self_contained(tmp_path, monkeypatch):
    import openpyxl  # 复用本机依赖，只在隔离子进程加载解析器，测试不下载依赖。
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "installed"))
    monkeypatch.delenv("ENLING_REPORT_ROOT", raising=False)
    monkeypatch.setattr(pkg.runtime, "prepare", lambda *_: str(Path(openpyxl.__file__).parents[1]))
    pack = pkg.build(ROOT / "applications/goods_overview", tmp_path)
    with ZipFile(pack) as archive:
        assert set(archive.namelist()) == {"main.py", "manifest.json", "vendor/overview/__init__.py",
                                           "vendor/overview/parser.py", "vendor/overview/goods_overview_columns.py"}
    meta = pkg.install(str(pack), pkg.digest(pack.read_bytes()))
    assert pkg.execute(meta["id"], {})["error"] == "未配置报表目录"


def test_component_lock(tmp_path):
    for source in ("tmall_main_review", "tmall_image_order", "tmall_image_check"):
        shutil.copytree(ROOT / "applications" / source, tmp_path / source)
    file = tmp_path / "tmall_image_order/app.json"
    data = json.loads(file.read_text("utf8"))
    file.write_text(json.dumps({**data, "version": "7.0.0"}), "utf8")
    with pytest.raises(ValueError, match="版本"):
        pkg.build(tmp_path / "tmall_main_review", tmp_path / "out")

