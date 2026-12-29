"""Chrome 可执行文件解析：环境变量与 Windows 注册表兜底。"""

# Path：构造假 chrome.exe。
from pathlib import Path

from taskhub_browser import launch


def test_find_chrome_prefers_tmall_env(monkeypatch, tmp_path):
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"MZ")
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.delenv("DOUDIAN_CHROME_PATH", raising=False)
    monkeypatch.delenv("PDD_CHROME_PATH", raising=False)
    monkeypatch.setenv("TMALL_CHROME_PATH", str(chrome))
    monkeypatch.setattr(launch, "_chrome_paths_from_windows_registry", lambda: [])
    monkeypatch.setattr(launch.shutil, "which", lambda *_a, **_k: None)
    assert launch.find_chrome_executable() == chrome


def test_find_chrome_uses_registry_when_env_dirs_miss(monkeypatch, tmp_path):
    chrome = tmp_path / "GoogleChrome" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_bytes(b"MZ")
    for key in (
        "CHROME_PATH",
        "DOUDIAN_CHROME_PATH",
        "TMALL_CHROME_PATH",
        "PDD_CHROME_PATH",
        "LOCALAPPDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(launch.shutil, "which", lambda *_a, **_k: None)
    monkeypatch.setattr(
        launch,
        "_chrome_paths_from_windows_registry",
        lambda: [Path("C:/missing/chrome.exe"), chrome],
    )
    assert launch.find_chrome_executable() == chrome
