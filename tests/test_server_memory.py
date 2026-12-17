"""用隔离的文件模拟 Windows、WSL 和 Docker 采样，核对总览显示的每层内存。"""

# json 和 sqlite3 分别模拟宿主机快照、升级前的历史文件。
import json
import sqlite3
# SimpleNamespace 用于只读快照接口，不连接实际任务库。
from types import SimpleNamespace

# pytest 用临时目录和 monkeypatch 切换环境，避免依赖测试机的 Docker 安装。
import pytest
from fastapi.testclient import TestClient  # 验证真实路由、权限和采样生命周期。

from taskhub_server import host_memory
from taskhub_server.app import task_logs
from taskhub_server.app.main import create_app
from taskhub_server.app.routers import server_memory as memory

_NOW = 1_800_000_000
_GIB = 1024 ** 3


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """Docker 看到 16 GiB，Windows 有 32 GiB，Server 容器使用 70 MiB。"""
    monkeypatch.setattr(memory, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(memory, "_CONTAINER", True)
    monkeypatch.setattr(memory, "_VIRTUAL_HOST", True)
    monkeypatch.setattr(memory, "_HOST_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(memory, "_CGROUP", tmp_path)
    monkeypatch.setattr(memory, "_physical_memory", lambda: (16 * _GIB, 14 * _GIB))
    (tmp_path / "memory.current").write_text(str(80 * 1024**2))
    (tmp_path / "memory.max").write_text("max")
    (tmp_path / "memory.stat").write_text(f"anon 1234\ninactive_file {10 * 1024**2}\n")
    return tmp_path / "history.db"


def test_host_file_and_container_are_distinct_and_survive_restart(desktop, monkeypatch):
    # 升级前的 samples 含 Docker 虚拟机读数，不得计入整机或 Server 的峰值。
    with sqlite3.connect(desktop) as db:
        db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY, used INTEGER, total INTEGER)")
        db.execute("INSERT INTO samples VALUES (?, 15, 16)", (_NOW - 3,))
    db.close()
    monkeypatch.setattr(host_memory, "_physical_memory", lambda: (32 * _GIB, 22 * _GIB))
    host_memory._write_sample(desktop.parent, _NOW - 4)
    first = memory._sample(desktop, None, _NOW)
    expected = (_NOW - 4, 10 * _GIB, 32 * _GIB)
    assert first["source"] == "windows"
    assert first["current"] == expected
    assert first["samples"] == [expected]
    container = first["container"]
    assert container["current"] == (_NOW, 70 * 1024**2, 16 * _GIB)
    assert not container["limited"]
    # 同一份文件反复读取仍按 Windows 原始时间去重，禁止伪造新采样。
    again = memory._sample(desktop, None, _NOW + 30)
    assert again["samples"] == [expected]
    assert len(again["container"]["samples"]) == 2
    expired = memory._sample(desktop, again, _NOW + 61)
    assert expired["source"] == "host_unavailable"
    assert expired["current"] is None and expired["samples"] == [expected]
    assert expired["container"]["current"]
    tomorrow = memory._sample(desktop, expired, _NOW + 86461)
    assert not tomorrow["samples"] and len(tomorrow["container"]["samples"]) == 1


def test_interrupted_host_write_keeps_last_sample_and_removes_temp(tmp_path, monkeypatch):
    monkeypatch.setattr(host_memory, "_physical_memory", lambda: (32 * _GIB, 22 * _GIB))
    host_memory._write_sample(tmp_path, _NOW)
    previous = (tmp_path / "memory.json").read_bytes()
    new_file = host_memory.NamedTemporaryFile

    def interrupted_file(**kwargs):
        # 模拟磁盘在临时文件已创建后写满，下一轮安装自检仍应只看见有效的 memory.json。
        stream = new_file(**kwargs)

        def fail_write(data):
            raise OSError("磁盘空间不足")

        stream.write = fail_write
        return stream

    monkeypatch.setattr(host_memory, "NamedTemporaryFile", interrupted_file)
    with pytest.raises(OSError, match="磁盘空间不足"):
        host_memory._write_sample(tmp_path, _NOW + 10)
    assert list(tmp_path.iterdir()) == [tmp_path / "memory.json"]
    assert (tmp_path / "memory.json").read_bytes() == previous


@pytest.mark.parametrize("bad", [
    None, "{", "[]", '{"ts":1800000000}', "x" * 8192,
    *[json.dumps(dict(source="windows", ts=ts, used=used, total=total)) for ts, used, total in (
        (_NOW + 60, 2, 3), (_NOW, -1, 3), (_NOW, 4, 3), (_NOW, True, 3), (_NOW, 1, 2**65),
    )],
])
def test_missing_or_corrupt_windows_sample_never_exposes_wsl_as_host(desktop, bad):
    if bad is not None:
        memory._HOST_FILE.write_text(bad)
    data = memory._sample(desktop, None, _NOW)
    assert data["source"] == "host_unavailable" and not data["samples"]
    assert data["current"] is None
    assert data["container"]["current"][1] == 70 * 1024**2


def test_container_limit_and_legacy_cgroup(desktop):
    (desktop.parent / "memory.max").write_text(str(_GIB))
    data = memory._sample(desktop, None, _NOW)
    assert data["container"]["limited"] and data["container"]["current"][2] == _GIB
    (desktop.parent / "memory.current").unlink()
    v1 = desktop.parent / "memory"
    v1.mkdir()
    (v1 / "memory.usage_in_bytes").write_text("12345")
    (v1 / "memory.limit_in_bytes").write_text(str(2**63 - 4096))
    (v1 / "memory.stat").write_text("inactive_file 123\ntotal_inactive_file 2345\n")
    data = memory._sample(desktop, None, _NOW + 30)
    assert data["container"]["current"] == (_NOW + 30, 10000, 16 * _GIB)
    assert not data["container"]["limited"]


def test_container_failure_does_not_hide_host_or_forge_fresh_samples(desktop, monkeypatch):
    monkeypatch.setattr(memory, "_VIRTUAL_HOST", False)
    first = memory._sample(desktop, None, _NOW)
    (desktop.parent / "memory.current").write_text("invalid")
    result = memory._sample(desktop, first, _NOW + 30)
    assert result["source"] == "linux" and result["current"][1:] == (2 * _GIB, 16 * _GIB)
    assert result["container"]["current"] is None
    assert result["container"]["samples"] == first["container"]["samples"]
    monkeypatch.setattr(memory, "time", SimpleNamespace(time=lambda: _NOW + 120))
    snapshot = memory.snapshot(SimpleNamespace(state=SimpleNamespace(memory=first)))
    assert not snapshot["current"] and not snapshot["container"]["current"]


def test_native_server_and_unwritable_history(desktop, monkeypatch):
    monkeypatch.setattr(memory, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(memory, "_CONTAINER", False)
    monkeypatch.setattr(memory, "_VIRTUAL_HOST", False)
    # 目录不能作为 SQLite 文件打开。只在内存积累样本也应能正常读取。
    first = memory._sample(desktop.parent, None, _NOW)
    result = memory._sample(desktop.parent, first, _NOW + 30)
    assert result["source"] == "windows"
    assert result["container"] is None
    assert result["current"][1:] == (2 * _GIB, 16 * _GIB)
    assert len(result["samples"]) == 2


def test_memory_endpoint_on_desktop_uses_existing_admin_auth(desktop, monkeypatch):
    monkeypatch.setenv("TASKHUB_TOKEN", "only-for-test")
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("APP_LOG_DIR", str(desktop.parent / "logs"))
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    with TestClient(create_app(db_path=desktop.parent / "tasks.db")) as client:
        url = "/api/admin/server-memory"
        assert client.get(url).status_code == 401
        res = client.get(url, headers={"X-Auth-Token": "only-for-test"})
        assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
        data = res.json()
        assert data["current"] is None and data["container"]["current"][1] == 70 * 1024**2
