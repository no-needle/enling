"""Windows 店铺 Chrome 的残留锁与启动竞态，不接触真实浏览器。"""
import sys
from types import SimpleNamespace

import pytest
from taskhub_browser import launch

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows 文件共享模式')
URL = 'http://127.0.0.1:9222'


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / '.chrome_profiles' / 'pdd_测试 店铺'
    root.mkdir(parents=True)
    (root / 'lockfile').touch()
    monkeypatch.setattr(launch, 'find_chrome_executable', lambda _: 'chrome.exe')
    monkeypatch.setattr(launch, 'probe_cdp', lambda *a, **k: False)
    monkeypatch.setattr(launch.time, 'sleep', lambda _: None)
    monkeypatch.setattr(launch.subprocess, 'Popen', lambda *a, **k: pytest.fail('意外启动'))
    monkeypatch.setattr(launch.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=''))
    return root


def start(profile):
    return launch.launch_chrome_with_cdp(cdp_url=URL, user_data_dir=profile, prefer_default_profile=False)


def test_stale_marker_preserved(profile, monkeypatch):
    monkeypatch.setattr(launch.subprocess, 'Popen', lambda *a, **k: SimpleNamespace(pid=42))
    assert start(profile)['pid'] == 42
    assert (profile / 'lockfile').exists()
    assert launch.chrome_profile_locked(profile)
    assert launch._launch_profile_busy(profile, isolated=False)


def test_real_open_file_blocks_launch(profile):
    with (profile / 'lockfile').open('rb'):
        with pytest.raises(launch.ChromeLaunchError, match='目录仍被占用'):
            start(profile)


def test_busy_profile_with_late_cdp(profile, monkeypatch):
    cmd = f'chrome.exe "--user-data-dir={profile}" --remote-debugging-port=9222'
    monkeypatch.setattr(launch.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=cmd))
    assert not launch._windows_profile_running(profile.parent, port=9222)
    assert not launch._windows_profile_running(profile, port=922)
    with pytest.raises(launch.ChromeLaunchError, match='目录仍被占用'):
        start(profile)
    monkeypatch.setattr(launch, 'probe_cdp', lambda *a, **k: True)
    assert start(profile)['launched'] is False
    cmd = cmd.replace('9222', '9223')
    with pytest.raises(launch.ChromeLaunchError, match='未确认属于'):
        start(profile)


def test_unknown_owner_blocks_launch(profile, monkeypatch):
    def unavailable(*a, **k):
        raise OSError('CIM unavailable')
    monkeypatch.setattr(launch.subprocess, 'run', unavailable)
    with pytest.raises(launch.ChromeLaunchError, match='目录仍被占用'):
        start(profile)
