import json
from pathlib import Path
import pytest
import enling_plugins as plugins
from taskhub_sdk.local import get_job, list_jobs

NAME = "plugin_order_summary"


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "worker"))
    folder = Path(__file__).resolve().parents[1] / "applications/order_summary"
    path = plugins.build(folder, tmp_path)
    return str(path), plugins.digest(path.read_bytes())


def test_install_run(package):
    plugins.install(*package)
    plugins.install(*package)
    assert NAME in list_jobs()
    assert get_job(NAME)({"amounts": [123, 456]})["total_cents"] == 579
    assert not get_job(NAME)({"amounts": ["bad"]})["ok"]


def test_pointer_isolation(package, monkeypatch):
    plugins.install(*package)
    bad = plugins.root() / "plugin_bad"
    bad.mkdir()
    (bad / "active.json").write_text("{")
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    assert NAME in list_jobs() and "plugin_bad" not in list_jobs()
    assert get_job(NAME)({"amounts": [1]})["total_cents"] == 1
    monkeypatch.setenv("ENLING_PLUGIN_SYNC", "1")
    monkeypatch.delenv("ENLING_PLUGIN_PUBLIC_KEY", raising=False)
    assert NAME not in list_jobs()


def test_verification(package):
    with pytest.raises(ValueError):
        plugins.install(package[0], "0" * 64)
    assert NAME not in list_jobs()
    plugins.install(*package)
    (plugins.root() / NAME / "1.1.0.enplugin").write_bytes(b"broken")
    with pytest.raises(ValueError):
        get_job(NAME)({})


def test_rollback(package, tmp_path):
    plugins.install(*package)
    for version in ("2.0.0", "1.1.0"):
        meta = dict(api=1, id=NAME, version=version, entry="main:run")
        (tmp_path / "manifest.json").write_text(json.dumps(meta))
        (tmp_path / "main.py").write_text("def run(ctx): return {'ok': True, 'new': True}")
        path = plugins.build(tmp_path, tmp_path / version)
        if version == "1.1.0":
            with pytest.raises(ValueError):
                plugins.install(str(path), plugins.digest(path.read_bytes()))
        else:
            plugins.install(str(path), plugins.digest(path.read_bytes()))
    assert get_job(NAME)({})["new"]
    plugins.activate(NAME, "1.1.0")
    assert get_job(NAME)({})["count"] == 0


def test_plugin_sdk_cli(package, tmp_path, monkeypatch, capsys):
    """插件与普通任务走相同 CLI，仍由设备校验安装包和运行身份。"""
    from taskhub_sdk.__main__ import _main
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("TASKHUB_APP_HOME", str(tmp_path / "versions"))
    monkeypatch.setenv("TASKHUB_INSTALLED_ONLY", "1")
    plugins.install(*package)
    assert _main(["run", NAME, "--payload", '{"amounts":[1,2]}']) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert _main(["run", NAME, "--payload", '{"amounts":["bad"]}']) == 2
